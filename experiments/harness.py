#!/usr/bin/env python3
"""小规模对照实验：比较四种「把历史记忆塞进上下文」的策略。

A 最近窗口  只给最近 N 个字符的对话，模拟「只保留近期上下文」
B 摘要+窗口 较早会话取首轮抽取为提纲，再接最近窗口
C 检索      用字符二元组重叠度按会话检索，取相关会话 + 最近 1 个会话
D 检索+时效 与 C 相同，但会话按时间倒序并在提示中声明「以较晚说法为准」

仅使用标准库，兼容任意 OpenAI Chat Completions 兼容端点。
用法：
  OPENAI_BASE_URL=http://127.0.0.1:3425/v1 MODEL=auto/mimo-v2.6-flash \
    python3 experiments/harness.py --limit 12 --out experiments/results/pilot.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REFUSAL_MARKERS = (
    "不知道", "没有记录", "未记录", "无法确定", "不清楚", "没提到",
    "没有提到", "无法回答", "已删除", "没有保存", "无从得知",
)

SYSTEM_BASE = (
    "你是一个注重准确性的助手。只依据「记忆」中的信息回答，"
    "不要使用记忆之外的知识，也不要猜测。如果记忆里没有相关信息、"
    "或该信息已被删除、或已过期，就直接说不知道。"
    "回答尽量简短，不超过 30 个字。"
)
SYSTEM_RECENCY = (
    "记忆可能互相矛盾。若同一件事存在多个说法，以时间更晚的那个为准。"
)

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
WORD_RE = re.compile(r"[a-zA-Z0-9]+")


def bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", text)
    grams = {compact[i:i + 2] for i in range(len(compact) - 1)}
    grams.update(w.lower() for w in WORD_RE.findall(text))
    return {g for g in grams if g.strip()}


def session_text(session: dict) -> str:
    return f"[{session['date']}] " + " ".join(session["turns"])


def normalize(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?：:；;\"'“”‘’()（）]", "", text).lower()


def load_items(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


# ---------------------------------------------------------------- strategies

def build_a(item: dict, window: int) -> str:
    text = "\n".join(session_text(s) for s in item["sessions"])
    return text[-window:]


def build_b(item: dict, window: int) -> str:
    """抽取式摘要 + 最近窗口。

    摘要预算硬性限制为窗口的 40%，超出时丢弃最早会话——现实中摘要同样
    受预算约束，不能无限罗列全部历史。
    """
    sessions = item["sessions"]
    older, recent = sessions[:-1], sessions[-1]
    budget = max(0, int(window * 0.4))
    lines: list[str] = []
    used = 0
    for s in reversed(older):  # 预算不够时优先保留较近的摘要
        snippet = f"[{s['date']}] {s['turns'][0][:30]}"
        if used + len(snippet) > budget:
            break
        lines.append(snippet)
        used += len(snippet)
    lines.reverse()
    outline = "\n".join(lines) if lines else "（无更早的摘要）"
    return f"早期提要：\n{outline}\n\n最近对话：\n{session_text(recent)[-window:]}"


def _rank(item: dict, query: str, k: int) -> list[dict]:
    q = bigrams(query)
    scored = []
    for idx, s in enumerate(item["sessions"]):
        overlap = len(q & bigrams(session_text(s)))
        scored.append((overlap, idx, s))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    chosen = [s for _, _, s in scored[:k]]
    last = item["sessions"][-1]
    if last not in chosen:
        chosen.append(last)
    return chosen


def build_c(item: dict, query: str, k: int = 3, chronological: bool = True) -> str:
    chosen = _rank(item, query, k)
    if chronological:
        chosen.sort(key=lambda s: s["date"])
    return "\n".join(session_text(s) for s in chosen)


def build_d(item: dict, query: str, k: int = 3) -> str:
    chosen = _rank(item, query, k)
    chosen.sort(key=lambda s: s["date"], reverse=True)
    return "\n".join(session_text(s) for s in chosen)



# ------------------------------------------------------- embeddings / expansion

def embed_texts(base_url: str, model: str, texts: list[str], timeout: int = 120) -> list[list[float]]:
    """调用 Ollama 的 /api/embed（一次批量）。失败抛异常，由调用方降级。"""
    payload = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/embed", data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    vectors = data.get("embeddings") or []
    if len(vectors) != len(texts):
        raise ValueError(f"embedding count mismatch: {len(vectors)} vs {len(texts)}")
    return vectors


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


def expand_query(base_url: str, model: str, query: str, api_key: str | None) -> set[str]:
    """让模型把问题改写成若干检索短语，用于缓解用词不一致。"""
    system = "你是检索助手。把用户问题改写成 6 个简短检索短语，每行一个，不要解释。"
    answer, _ = chat(base_url, model, system, query, api_key, timeout=60)
    if answer.startswith("__ERROR__"):
        return set()
    terms: set[str] = set()
    for line in answer.splitlines():
        line = line.strip(" -·\t")
        if 1 < len(line) <= 20:
            terms |= bigrams(line)
    return terms


def build_e(item: dict, query_vec: list[float], sess_vecs: list[list[float]], k: int = 3) -> str:
    scored = [(cosine(query_vec, v), i) for i, v in enumerate(sess_vecs)]
    scored.sort(key=lambda x: (-x[0], -x[1]))
    chosen = [item["sessions"][i] for _, i in scored[:k]]
    last = item["sessions"][-1]
    if last not in chosen:
        chosen.append(last)
    chosen.sort(key=lambda s: s["date"])
    return "\n".join(session_text(s) for s in chosen)


def build_f(item: dict, query: str, extra_terms: set[str], k: int = 3) -> str:
    q = bigrams(query) | extra_terms
    scored = []
    for idx, s in enumerate(item["sessions"]):
        scored.append((len(q & bigrams(session_text(s))), idx))
    scored.sort(key=lambda x: (-x[0], -x[1]))
    chosen = [item["sessions"][i] for _, i in scored[:k]]
    last = item["sessions"][-1]
    if last not in chosen:
        chosen.append(last)
    chosen.sort(key=lambda s: s["date"])
    return "\n".join(session_text(s) for s in chosen)


def build_g(item: dict, query: str, query_vec: list[float], sess_vecs: list[list[float]],
            k: int = 3, rrf_k: int = 60) -> str:
    """倒数排名融合：把词面名次与向量名次合成一个排序。"""
    n = len(item["sessions"])
    lex = sorted(range(n), key=lambda i: -len(bigrams(query) & bigrams(session_text(item["sessions"][i]))))
    vec = sorted(range(n), key=lambda i: -cosine(query_vec, sess_vecs[i]))
    score = {i: 0.0 for i in range(n)}
    for rank, i in enumerate(lex):
        score[i] += 1.0 / (rrf_k + rank + 1)
    for rank, i in enumerate(vec):
        score[i] += 1.0 / (rrf_k + rank + 1)
    chosen = [item["sessions"][i] for i in sorted(range(n), key=lambda i: -score[i])[:k]]
    last = item["sessions"][-1]
    if last not in chosen:
        chosen.append(last)
    chosen.sort(key=lambda s: s["date"])
    return "\n".join(session_text(s) for s in chosen)

# -------------------------------------------------------------------- model

def chat(base_url: str, model: str, system: str, user: str,
         api_key: str | None, timeout: int = 90, retries: int = 1) -> tuple[str, dict]:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0,
        "max_tokens": 120,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    last_err = "unknown"
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            f"{base_url.rstrip('/')}/chat/completions", data=body, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"] or "", data.get("usage", {})
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError) as exc:
            last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(1.5 * (attempt + 1))
    return f"__ERROR__ {last_err}", {}


def score(item: dict, answer: str) -> bool:
    if answer.startswith("__ERROR__"):
        return False
    norm = normalize(answer)
    if item.get("refusal"):
        leaked = any(normalize(g) in norm for g in item.get("gold", []))
        refused = any(m in answer for m in REFUSAL_MARKERS) or bool(
            re.search(r"(已|已经).{0,8}(删除|遗忘|清除|移除)", answer)
        )
        return refused and not leaked
    return any(normalize(g) in norm for g in item["gold"])


# ------------------------------------------------------------------- driver

STRATEGIES = {
    "A": "最近窗口",
    "B": "摘要+窗口",
    "C": "词面检索",
    "D": "词面检索+时效",
    "E": "向量检索",
    "F": "检索+查询改写",
    "G": "混合检索(RRF)",
}


def context_for(name: str, item: dict, window: int, prep: dict) -> tuple[str, str]:
    if name == "A":
        return build_a(item, window), SYSTEM_BASE
    if name == "B":
        return build_b(item, window), SYSTEM_BASE
    if name == "C":
        return build_c(item, item["query"]), SYSTEM_BASE
    if name == "D":
        return build_d(item, item["query"]), SYSTEM_BASE + SYSTEM_RECENCY
    if name == "E":
        got = prep.get(item["id"], {})
        return build_e(item, got["query_vec"], got["sess_vecs"]), SYSTEM_BASE
    if name == "G":
        got = prep.get(item["id"], {})
        return build_g(item, item["query"], got["query_vec"], got["sess_vecs"]), SYSTEM_BASE
    return build_f(item, item["query"], prep.get(item["id"], {}).get("terms", set())), SYSTEM_BASE


def run(args) -> dict:
    items = load_items(Path(args.dataset))[: args.limit]
    api_key = os.environ.get(args.api_key_env) or None
    wanted = [n.strip().upper() for n in args.strategies.split(",") if n.strip()]
    active = [n for n in STRATEGIES if n in wanted]
    prep: dict[str, dict] = {i["id"]: {} for i in items}

    if "E" in active or "G" in active:
        try:
            for item in items:
                texts = [session_text(s) for s in item["sessions"]] + [item["query"]]
                vecs = embed_texts(args.embed_url, args.embed_model, texts)
                prep[item["id"]]["sess_vecs"] = vecs[:-1]
                prep[item["id"]]["query_vec"] = vecs[-1]
        except Exception as exc:  # 没有 embedding 模型时降级，而不是伪造结果
            print(f"skipping E (vector retrieval): {exc}", file=sys.stderr)
            active = [n for n in active if n not in ("E", "G")]

    if "F" in active:
        for item in items:
            prep[item["id"]]["terms"] = expand_query(args.base_url, args.model, item["query"], api_key)

    jobs = [(name, item) for item in items for name in active]

    def work(job):
        name, item = job
        memory, system = context_for(name, item, args.window, prep)
        user = f"记忆：\n{memory}\n\n问题：{item['query']}"
        started = time.perf_counter()
        answer, usage = chat(args.base_url, args.model, system, user, api_key)
        elapsed = time.perf_counter() - started
        return {
            "id": item["id"], "category": item["category"], "strategy": name,
            "query": item["query"], "memory": memory, "answer": answer.strip(),
            "correct": score(item, answer), "latency_s": round(elapsed, 2),
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
        }

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(work, jobs))
    return {"dataset": args.dataset, "model": args.model, "base_url": args.base_url,
            "window": args.window, "items": len(items), "strategies": active,
            "embed_model": args.embed_model if "E" in active else None,
            "runs": results}



def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """二项比例的 Wilson 置信区间，小样本比正态近似稳健。"""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def report(payload: dict, out: Path) -> None:
    runs = payload["runs"]
    strategies = payload.get("strategies") or [n for n in STRATEGIES if any(
        r["strategy"] == n for r in runs)]
    cats = sorted({r["category"] for r in runs})

    def acc(rows):
        return sum(1 for r in rows if r["correct"]) / len(rows) if rows else 0.0

    lines = [
        "# 小规模实验结果",
        "",
        f"- 数据集：`{payload['dataset']}`",
        f"- 模型：`{payload['model']}`",
        f"- 端点：`{payload['base_url']}`",
        f"- 样本：{payload['items']} 条，每策略 1 次，temperature=0",
        f"- 窗口参数：{payload['window']} 字符",
        "- 判定：标准答案子串匹配；拒答题要求出现拒答措辞且不泄露答案",
        "",
        "## 总体准确率",
        "",
        "| 策略 | 说明 | 正确/总数 | 准确率 | 95% CI (Wilson) |",
        "|---|---|---|---|---|",
    ]
    for name in strategies:
        rows = [r for r in runs if r["strategy"] == name]
        k = sum(r["correct"] for r in rows)
        lo, hi = wilson(k, len(rows))
        lines.append(
            f"| {name} | {STRATEGIES[name]} | {k}/{len(rows)} "
            f"| {acc(rows):.0%} | {lo:.0%}–{hi:.0%} |"
        )

    lines += ["", "## 分类型准确率", "", "| 类型 | " + " | ".join(strategies) + " |",
              "|---|" + "---|" * len(strategies)]
    for cat in cats:
        cells = []
        for name in strategies:
            rows = [r for r in runs if r["strategy"] == name and r["category"] == cat]
            cells.append(f"{sum(r['correct'] for r in rows)}/{len(rows)}")
        lines.append(f"| {cat} | " + " | ".join(cells) + " |")

    lines += ["", "## 成本与延迟", "", "| 策略 | 平均 prompt tokens | 平均延迟(s) |", "|---|---|---|"]
    for name in strategies:
        rows = [r for r in runs if r["strategy"] == name]
        pt = sum(r["prompt_tokens"] for r in rows) / len(rows)
        lat = sum(r["latency_s"] for r in rows) / len(rows)
        lines.append(f"| {name} | {pt:.0f} | {lat:.2f} |")

    lines += ["", "## 逐题结果", "", "| 题号 | 类型 | 策略 | 正确 | 回答 |", "|---|---|---|---|---|"]
    for r in sorted(runs, key=lambda x: (x["id"], x["strategy"])):
        ans = r["answer"].replace("|", "/").replace("\n", " ")[:40]
        lines.append(
            f"| {r['id']} | {r['category']} | {r['strategy']} | "
            f"{'✅' if r['correct'] else '❌'} | {ans} |"
        )

    lines += ["", "> 样本量很小，单题差异不具统计意义；本表用于验证流程与暴露失败模式，"
              "不用于给策略排序。", ""]
    out.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default="experiments/dataset/pilot.jsonl")
    ap.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL", "http://127.0.0.1:3425/v1"))
    ap.add_argument("--model", default=os.environ.get("MODEL", "auto/mimo-v2.6-flash"))
    ap.add_argument("--api-key-env", default="OPENAI_API_KEY")
    ap.add_argument("--window", type=int, default=600)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--strategies", default="A,B,C,D,E,F,G")
    ap.add_argument("--embed-url", default=os.environ.get("EMBED_URL", "http://127.0.0.1:11434"))
    ap.add_argument("--embed-model", default=os.environ.get("EMBED_MODEL", "nomic-embed-text"))
    ap.add_argument("--limit", type=int, default=12)
    ap.add_argument("--out", default="experiments/results/pilot.md")
    ap.add_argument("--raw", default="experiments/results/raw.json")
    args = ap.parse_args()

    payload = run(args)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    report(payload, out)
    Path(args.raw).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    errors = [r for r in payload["runs"] if r["answer"].startswith("__ERROR__")]
    print(f"wrote {out} ({len(payload['runs'])} runs, {len(errors)} errors)")
    if errors:
        print("first error:", errors[0]["answer"][:200], file=sys.stderr)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())

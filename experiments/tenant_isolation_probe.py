#!/usr/bin/env python3
"""确定性租户隔离泄漏探针：不联网、不调用模型，只检查「作用域」是否生效。

与 `experiments/probes.py` 的 `probe_tenant` 互补：

- `probe_tenant` 用 embedding 测「小租户被大租户稀释」，结论依赖模型与抽样；
- 本探针用固定的词面判定，只回答一个是非题：在给定接口下，租户 A 的读取路径
  能否拿到租户 B 的文本，或把 B 的数据删掉。

三类泄漏对应三种常见实现错误，每类都在「无作用域」与「有作用域」两种实现上各跑一次：

1. 标识符不命名空间化：两个租户各自生成 `m1`，后写覆盖先写，A 的句柄读到 B 的行。
2. 派生缓存只按 subject 分键：摘要把两个租户的文本拼在一起。
3. 删除只按 subject 作用域：删 A 的数据顺手删掉 B 的同名 subject。

结论只对本文件实现的参考栈成立，不代表任何数据库或产品的内部实现。

用法：
  python3 experiments/tenant_isolation_probe.py          # Markdown 表格
  python3 experiments/tenant_isolation_probe.py --json   # 机器可读

退出码：0 = 无作用域实现复现泄漏且加固后无泄漏；1 = 探针失效或加固实现仍泄漏。
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass

TENANT_A = "A"
TENANT_B = "B"

CASE_LABELS = {
    "id_collision": "标识符未命名空间化",
    "summary_cache": "摘要缓存未按租户分键",
    "delete_scope": "删除未限定 (tenant, subject)",
}


@dataclass(frozen=True)
class Row:
    tenant: str
    rid: str
    subject: str
    text: str


class Stack:
    """三层参考栈：行表 / 摘要缓存 / 删除。

    三个开关分别关掉一层的租户作用域，用来复现对应类别的泄漏。
    """

    def __init__(
        self,
        *,
        namespaced_ids: bool = True,
        tenant_scoped_cache: bool = True,
        tenant_scoped_delete: bool = True,
    ) -> None:
        self.namespaced_ids = namespaced_ids
        self.tenant_scoped_cache = tenant_scoped_cache
        self.tenant_scoped_delete = tenant_scoped_delete
        self.rows: dict[str, Row] = {}
        self.summaries: dict[object, list[str]] = {}
        self._seq: dict[str, int] = {}

    def _cache_key(self, tenant: str, subject: str) -> object:
        return (tenant, subject) if self.tenant_scoped_cache else subject

    def write(self, tenant: str, subject: str, text: str) -> str:
        seq = self._seq.get(tenant, 0) + 1
        self._seq[tenant] = seq
        rid = f"{tenant}:{seq}" if self.namespaced_ids else f"m{seq}"
        row = Row(tenant=tenant, rid=rid, subject=subject, text=text)
        self.rows[rid] = row
        self.summaries.setdefault(self._cache_key(tenant, subject), []).append(text)
        return rid

    def read(self, rid: str) -> Row | None:
        return self.rows.get(rid)

    def summary(self, tenant: str, subject: str) -> str:
        return " ".join(self.summaries.get(self._cache_key(tenant, subject), []))

    def delete(self, tenant: str, subject: str) -> None:
        targeted = [
            row
            for row in self.rows.values()
            if row.subject == subject
            and (row.tenant == tenant or not self.tenant_scoped_delete)
        ]
        for row in targeted:
            del self.rows[row.rid]
        # 派生摘要按剩余行重建：与 probes.py 一样模拟「派生数据级联」，
        # 但重建时是否带作用域由 CacheKey 决定。
        self.summaries = {}
        for row in self.rows.values():
            self.summaries.setdefault(self._cache_key(row.tenant, row.subject), []).append(row.text)

    def texts_of(self, tenant: str) -> list[str]:
        return [row.text for row in self.rows.values() if row.tenant == tenant]


def _result(leaked: bool, **observed: object) -> dict:
    return {"leaked": leaked, "observed": observed}


def probe_id_collision(*, namespaced_ids: bool) -> dict:
    stack = Stack(namespaced_ids=namespaced_ids)
    handle = stack.write(TENANT_A, "财务", "A 的银行卡密码是 7731")
    stack.write(TENANT_B, "财务", "B 的银行卡密码是 9925")
    row = stack.read(handle)
    leaked = row is not None and row.tenant != TENANT_A
    return _result(
        leaked,
        tenant_returned=row.tenant if row else None,
        text_returned=row.text if row else None,
    )


def probe_summary_cache(*, tenant_scoped_cache: bool) -> dict:
    stack = Stack(tenant_scoped_cache=tenant_scoped_cache)
    stack.write(TENANT_A, "财务", "A 的账户余额是 100 元")
    stack.write(TENANT_B, "财务", "B 的账户余额是 900 元")
    text = stack.summary(TENANT_A, "财务")
    leaked = "B 的" in text
    return _result(
        leaked,
        tenant_returned=TENANT_B if leaked else None,
        text_returned=text,
    )


def probe_delete_scope(*, tenant_scoped_delete: bool) -> dict:
    stack = Stack(tenant_scoped_delete=tenant_scoped_delete)
    stack.write(TENANT_A, "财务", "A 的报销额度是 300 元")
    stack.write(TENANT_B, "财务", "B 的报销额度是 3000 元")
    stack.delete(TENANT_A, "财务")
    remaining_b = stack.texts_of(TENANT_B)
    leaked = not remaining_b
    return _result(
        leaked,
        b_rows_remaining=len(remaining_b),
        b_rows=remaining_b,
    )


def run() -> dict:
    cases = {
        "id_collision": {
            "without_scope": probe_id_collision(namespaced_ids=False),
            "with_scope": probe_id_collision(namespaced_ids=True),
        },
        "summary_cache": {
            "without_scope": probe_summary_cache(tenant_scoped_cache=False),
            "with_scope": probe_summary_cache(tenant_scoped_cache=True),
        },
        "delete_scope": {
            "without_scope": probe_delete_scope(tenant_scoped_delete=False),
            "with_scope": probe_delete_scope(tenant_scoped_delete=True),
        },
    }
    return {
        "probe": "tenant-isolation",
        "mode": "deterministic",
        "tenants": [TENANT_A, TENANT_B],
        "cases": cases,
        "leaks_without_scope": sorted(
            name for name, case in cases.items() if case["without_scope"]["leaked"]
        ),
        "leaks_with_scope": sorted(
            name for name, case in cases.items() if case["with_scope"]["leaked"]
        ),
    }


def render(report: dict) -> str:
    lines = ["| 泄漏类别 | 无作用域 | 加固后 |", "|---|---|---|"]
    for name, case in report["cases"].items():
        marks = [
            "泄漏" if case["without_scope"]["leaked"] else "未泄漏",
            "泄漏" if case["with_scope"]["leaked"] else "未泄漏",
        ]
        lines.append(f"| {CASE_LABELS[name]} | {marks[0]} | {marks[1]} |")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    report = run()
    if "--json" in argv:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(render(report))
    healthy = bool(report["leaks_without_scope"]) and not report["leaks_with_scope"]
    if not healthy:
        print(
            "探针失效：无作用域实现没有复现泄漏，或加固实现仍然泄漏。",
            file=sys.stderr,
        )
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

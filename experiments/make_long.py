#!/usr/bin/env python3
"""为 pilot 数据集追加干扰会话，生成「长历史」变体。

动机：pilot 原始 12 条样本的会话很短，最近窗口（600 字符）能装下全部历史，
导致 A/B/C/D 全部满分（天花板效应），实验无法区分策略。真实场景中历史
远长于上下文预算，因此构造长历史变体，只改变历史长度这一个变量。

用法：python3 experiments/make_long.py --before 4 --after 8
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

# 与所有评测事实无关的闲聊，用于占满上下文预算
DISTRACTORS = [
    ("今天早高峰的地铁特别拥挤，我在换乘站等了快二十分钟才挤上去，到公司的时候已经迟到了五分钟，感觉整个人的状态都被打乱了。", "早高峰确实难受，明天可以试试提前一刻钟出门。"),
    ("中午和同事去楼下吃了一碗番茄鸡蛋面，味道一般，但是价格还算便宜，吃完顺便在附近走了两圈消食。", "听起来还行，饭后走走对身体好。"),
    ("下午要开一个两小时的季度评审会，材料我还没看完，估计得在会议开始前快速扫一遍关键页。", "记得先看结论页和风险项，效率会高一些。"),
    ("我把阳台那盆绿萝换了个大一点的盆，根已经长满了，顺便把土也换成了新买的营养土。", "换盆后先放在散射光的地方，别马上暴晒。"),
    ("晚上准备看一部上世纪的老电影，据说节奏很慢，但画面和配乐都很讲究，适合安安静静看完。", "慢节奏的片子适合周末，记得别熬夜。"),
    ("昨天傍晚跑了五公里，今天小腿有点酸，下楼的时候明显感觉使不上劲。", "注意拉伸，实在酸就休息一天。"),
    ("这周天气预报说周三开始降温，最低可能到零下，我得把厚外套找出来。", "降温幅度不小，早晚出门记得加衣服。"),
    ("我在读一本讲城市历史的书，里面讲到很多老街区是怎么一步步变成现在这样的，读起来比想象中有意思。", "城市史确实容易读出画面感。"),
    ("周末打算去逛一逛城南的旧书店，听说那边有一家开了三十多年，老板还留着很多绝版的旧杂志。", "旧书店常有意外惊喜，慢慢翻。"),
    ("邻居家的小狗最近一直在叫，尤其是晚上，我怀疑是主人最近加班回家太晚。", "可以礼貌地和邻居沟通一下时间安排。"),
    ("手机系统刚更新完，动画是顺滑了，但是打开相册明显变卡，重启一次好像好了一点。", "先观察两天，还卡就清一下缓存。"),
    ("楼下那家咖啡店换了新菜单，把原来常喝的那款下架了，我只好试了一个没喝过的口味，居然还不错。", "换菜单也是换心情，可以多试两款。"),
    ("写周报花了整整一个下午，主要是整理这周的数据和结论，反复改了三遍才觉得能看。", "周报最花时间的往往是取舍，不是写作。"),
    ("我把书架重新按颜色排了一遍，从深到浅，虽然找书变难了，但看着确实舒服。", "好看优先还是好用优先，各有各的道理。"),
    ("晚饭做了清炒时蔬，只放了盐和一点蒜，吃起来意外地清爽。", "清淡一点，晚上睡得更踏实。"),
    ("早上闹钟没响，醒来的时候已经八点二十，刷牙洗脸换衣服一共花了十分钟就冲出门了。", "设一个备用闹钟，或者把手机放远一点。"),
    ("这周把家里的小储物间彻底整理了一遍，扔掉了两大袋东西，发现好多买来就没用过的小家电。", "整理完空间感会好很多，也提醒自己别再冲动下单。"),
    ("最近在学着自己做手冲咖啡，水温总是控制不好，同一款豆子冲出来味道差别很大。", "先固定水温再调研磨度，变量少一点更容易复现。"),
    ("公司楼下新开了一家便利店，晚上十点还营业，加班的时候买点东西方便多了。", "方便是方便，注意别总拿它当晚饭。"),
    ("我把去年拍的照片整理成了几个相册，按季节分类，翻到冬天那组的时候还挺感慨的。", "按时间线整理照片，回头看会有惊喜。"),
]


def pad(items: list[dict], before: int, after: int) -> list[dict]:
    out = []
    for idx, item in enumerate(items):
        sessions = list(item["sessions"])
        # 从干扰池里轮转取用，保证每条样本看到的噪声不同
        picks = [DISTRACTORS[(idx * 3 + i) % len(DISTRACTORS)] for i in range(before + after)]
        head = [{"date": f"2025-0{(i % 9) + 1}-1{i % 9}", "turns": list(picks[i])}
                for i in range(before)]
        tail = [{"date": f"2026-0{(i % 9) + 1}-2{i % 9}", "turns": list(picks[before + i])}
                for i in range(after)]
        new = dict(item)
        new["sessions"] = head + sessions + tail
        new["variant"] = f"long(+{before}/+{after})"
        out.append(new)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="experiments/dataset/pilot.jsonl")
    ap.add_argument("--dst", default="experiments/dataset/pilot-long.jsonl")
    ap.add_argument("--before", type=int, default=4)
    ap.add_argument("--after", type=int, default=8)
    args = ap.parse_args()

    items = [json.loads(line) for line in
             Path(args.src).read_text(encoding="utf-8").splitlines() if line.strip()]
    long_items = pad(items, args.before, args.after)
    Path(args.dst).write_text(
        "\n".join(json.dumps(i, ensure_ascii=False) for i in long_items) + "\n",
        encoding="utf-8",
    )
    total_chars = [sum(len(" ".join(s["turns"])) for s in i["sessions"]) for i in long_items]
    print(f"wrote {args.dst}: {len(long_items)} items, "
          f"history chars min={min(total_chars)} max={max(total_chars)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

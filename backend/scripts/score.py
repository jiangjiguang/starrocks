"""score.py — 量召回率

用法：
    cd backend
    uv run python scripts/score.py                 # 混合检索，top-5
    uv run python scripts/score.py --no-hybrid     # 纯向量，用来对比
    uv run python scripts/score.py --topk 3

产出：
    eval/report.md   可以直接贴进 docs/03-eval.md

看三个数：
    1. 总体召回率@5        —— 对照 00-spec.md 的 DoD（≥85%）
    2. 按 leak 拆分        —— 带名字 vs 不带名字，差多少
    3. 超范围题的最近距离  —— 用来定拒答阈值
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from client import embed_one
from retrieve import KEY_PATTERN, exact_search, keyword_search, merge, vector_search

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "eval" / "questions.jsonl"
OUT = ROOT / "eval" / "report.md"


def retrieve_one(q: str, topk: int, hybrid: bool) -> list[dict]:
    qv = embed_one(q)
    rows = vector_search(qv, topk * 2, None)
    if not hybrid:
        return rows[:topk]
    tokens = list(dict.fromkeys(KEY_PATTERN.findall(q)))
    if tokens:
        rows = merge(keyword_search(tokens, topk, None), rows, topk,
                     exact_search(tokens, topk, None))
    else:
        rows = rows[:topk]
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--no-hybrid", action="store_true")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    qs = [json.loads(l) for l in QUESTIONS.open(encoding="utf-8") if l.strip()]
    answerable = [x for x in qs if x["gold_ids"]]
    oos = [x for x in qs if not x["gold_ids"]]

    hits: dict[str, bool] = {}
    misses: list[dict] = []
    oos_min_dist: list[tuple[str, float]] = []

    for i, item in enumerate(qs, 1):
        rows = retrieve_one(item["q"], args.topk, not args.no_hybrid)
        got = {r["id"] for r in rows}
        best = rows[0]["distance"] if rows else 1.0

        if not item["gold_ids"]:
            oos_min_dist.append((item["q"], best))
            print(f"  [{i}/{len(qs)}] oos  最近距离={best:.3f}  {item['q'][:40]}")
            continue

        ok = bool(got & set(item["gold_ids"]))
        hits[item["id"]] = ok
        if not ok:
            misses.append({"item": item, "got": [r["id"] for r in rows]})
        print(f"  [{i}/{len(qs)}] {'✅' if ok else '❌'}  {item['q'][:42]}")

    # --- 汇总 ---
    def rate(subset: list[dict]) -> tuple[int, int]:
        n = len(subset)
        h = sum(1 for x in subset if hits.get(x["id"]))
        return h, n

    total_h, total_n = rate(answerable)
    overall = total_h / total_n * 100 if total_n else 0.0

    by_type: dict[str, tuple[int, int]] = {}
    for t in ("fact", "error", "doc"):
        sub = [x for x in answerable if x["type"] == t]
        if sub:
            by_type[t] = rate(sub)

    leak_sub = [x for x in answerable if x["leak"]]
    noleak_sub = [x for x in answerable if not x["leak"]]
    leak_h, leak_n = rate(leak_sub)
    nl_h, nl_n = rate(noleak_sub)

    lines: list[str] = []
    mode = "纯向量" if args.no_hybrid else "混合检索（向量＋精确键）"
    lines.append(f"# 召回率报告\n")
    lines.append(f"- 方式：**{mode}**，top-{args.topk}")
    lines.append(f"- 题量：可答题 {total_n} 道，超范围 {len(oos)} 道\n")
    lines.append(f"## 总召回率@{args.topk}\n")
    lines.append(f"**{overall:.1f}%**（{total_h}/{total_n}）\n")
    lines.append("## 按题型\n")
    lines.append("| 题型 | 命中 | 召回率 |")
    lines.append("|---|---|---|")
    for t, (h, n) in by_type.items():
        lines.append(f"| {t} | {h}/{n} | {h / n * 100:.1f}% |")
    lines.append("")
    lines.append("## 按是否泄露参数名（关键）\n")
    lines.append("| 类型 | 命中 | 召回率 |")
    lines.append("|---|---|---|")
    lines.append(f"| 问题里带参数名/错误码 | {leak_h}/{leak_n} | {leak_h / leak_n * 100:.1f}% |")
    lines.append(f"| 问题里不带（纯语义） | {nl_h}/{nl_n} | {nl_h / nl_n * 100:.1f}% |")
    lines.append("")
    if oos_min_dist:
        ds = sorted(d for _, d in oos_min_dist)
        lines.append("## 超范围题的最近距离（用来定拒答阈值）\n")
        lines.append("| 问题 | top-1 距离 |")
        lines.append("|---|---|")
        for q, d in oos_min_dist:
            lines.append(f"| {q[:50]} | {d:.3f} |")
        lines.append("")
        lines.append(f"最低 {ds[0]:.3f} / 中位 {ds[len(ds) // 2]:.3f} / 最高 {ds[-1]:.3f}")
        lines.append("")
    if misses:
        lines.append("## 未召回的题（badcase）\n")
        for m in misses:
            it = m["item"]
            lines.append(f"- `{it['id']}` {it['q']}")
            lines.append(f"  - 期望：`{it['gold_ids'][0]}`")
            lines.append(f"  - 实际：`{', '.join(m['got'][:3])}`")
        lines.append("")

    report = "\n".join(lines)
    Path(args.out).write_text(report, encoding="utf-8")

    print("\n" + "=" * 50)
    print(f"总召回率@{args.topk}: {overall:.1f}%  ({total_h}/{total_n})")
    for t, (h, n) in by_type.items():
        print(f"  {t:<6}: {h / n * 100:5.1f}%  ({h}/{n})")
    print(f"  带名字  : {leak_h / leak_n * 100:5.1f}%  ({leak_h}/{leak_n})" if leak_n else "")
    print(f"  不带名字: {nl_h / nl_n * 100:5.1f}%  ({nl_h}/{nl_n})" if nl_n else "")
    print(f"\n报告已写入 {args.out}")


if __name__ == "__main__":
    main()

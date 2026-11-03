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

from retrieve import search

ROOT = Path(__file__).resolve().parents[2]
CHUNKS = ROOT / "data" / "parsed" / "chunks.jsonl"
QUESTIONS = ROOT / "eval" / "questions.jsonl"
OUT = ROOT / "eval" / "report.md"


def retrieve_one(q: str, topk: int, hybrid: bool) -> list[dict]:
    return search(q, topk, use_rerank=hybrid)


def load_gold_meta() -> dict[str, dict]:
    return {json.loads(l)["id"]: json.loads(l) for l in CHUNKS.open(encoding="utf-8")}


GOLD_META: dict[str, dict] = load_gold_meta()


def grade(item: dict, rows: list[dict]) -> tuple[bool, str]:
    """三级判定：exact > section > source。

    为什么不能只看 chunk id：
        同一篇文档被切成多个 chunk，正确答案常落在相邻块里；
        FE/BE 还有同名参数（sys_log_roll_num）。
        只认 id 会把"答案就在隔壁"误判成完全没召回到。
    """
    got = {r["id"] for r in rows}
    if got & set(item["gold_ids"]):
        return True, "exact"

    golds = [GOLD_META.get(g) for g in item["gold_ids"]]
    golds = [g for g in golds if g]

    for g in golds:
        gs, gsrc = (g.get("section") or ""), (g.get("source") or "")
        for r in rows:
            rs, rsrc = (r.get("section") or ""), (r.get("source") or "")
            if gs and rs and (gs.startswith(rs) or rs.startswith(gs)):
                return True, "section"
            if gsrc and gsrc == rsrc:
                return True, "source"
    return False, "miss"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--no-hybrid", action="store_true", help="关掉 rerank，只看向量")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args()

    qs = [json.loads(l) for l in QUESTIONS.open(encoding="utf-8") if l.strip()]
    answerable = [x for x in qs if x["gold_ids"]]
    oos = [x for x in qs if not x["gold_ids"]]

    hits: dict[str, bool] = {}
    levels: dict[str, str] = {}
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

        ok, level = grade(item, rows)
        hits[item["id"]] = ok
        levels[item["id"]] = level
        if level == "miss":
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

    from collections import Counter

    lv = Counter(levels.get(x["id"], "miss") for x in answerable)

    report = "\n".join(lines)
    Path(args.out).write_text(report, encoding="utf-8")

    # 给 Web 页面用的结构化结果
    (ROOT / "eval" / "recall.json").write_text(
        json.dumps(
            {
                "topk": args.topk,
                "mode": "vector_only" if args.no_hybrid else "hybrid+rerank",
                "overall": overall,
                "hits": total_h,
                "total": total_n,
                "by_type": {t: {"hit": h, "n": n} for t, (h, n) in by_type.items()},
                "by_leak": {
                    "leak": {"hit": leak_h, "n": leak_n},
                    "no_leak": {"hit": nl_h, "n": nl_n},
                },
                "levels": dict(lv),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print("\n" + "=" * 50)
    print(f"总召回率@{args.topk}: {overall:.1f}%  ({total_h}/{total_n})")
    print(f"  分级: exact={lv['exact']}  section={lv['section']}  source={lv['source']}  miss={lv['miss']}")
    for t, (h, n) in by_type.items():
        print(f"  {t:<6}: {h / n * 100:5.1f}%  ({h}/{n})")
    print(f"  带名字  : {leak_h / leak_n * 100:5.1f}%  ({leak_h}/{leak_n})" if leak_n else "")
    print(f"  不带名字: {nl_h / nl_n * 100:5.1f}%  ({nl_h}/{nl_n})" if nl_n else "")
    print(f"\n报告已写入 {args.out}")


if __name__ == "__main__":
    main()

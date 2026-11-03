"""bench.py — 分阶段延迟拆解

回答一个问题：4 秒到底花在哪？

    embed(问题) → 向量检索 → 精确键 → rerank → 生成

用法：
    cd backend
    uv run python scripts/bench.py --n 20
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from answer import HARD_DISTANCE_CUTOFF, SYSTEM, USER_TMPL, build_context
from client import chat_stream, embed_one, rerank
from retrieve import KEY_PATTERN, exact_search, keyword_search, merge, vector_search

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "eval" / "questions.jsonl"


def timed_pipeline(q: str, topk: int = 5, candidates: int = 20) -> dict:
    t0 = time.perf_counter()
    qv = embed_one(q)
    t_embed = time.perf_counter() - t0

    t = time.perf_counter()
    vec = vector_search(qv, candidates, None)
    t_vec = time.perf_counter() - t

    tokens = list(dict.fromkeys(KEY_PATTERN.findall(q)))
    t_ex = t_kw = 0.0
    exact = kw = []
    if tokens:
        t = time.perf_counter()
        exact = exact_search(tokens, topk * 2, None)
        t_ex = time.perf_counter() - t
        t = time.perf_counter()
        kw = keyword_search(tokens, topk * 2, None)
        t_kw = time.perf_counter() - t

    merged = merge(kw, vec, candidates, exact)

    t = time.perf_counter()
    if len(merged) > topk:
        scored = rerank(q, [r["text"] for r in merged], top_n=topk)
        rows = [{**merged[i], "rerank_score": s} for i, s in scored]
    else:
        rows = merged[:topk]
    t_rerank = time.perf_counter() - t

    ttft = 0.0
    if not rows or rows[0]["distance"] > HARD_DISTANCE_CUTOFF:
        t_gen = 0.0
        refused = True
    else:
        ctx = build_context(rows)
        t = time.perf_counter()
        first = None
        for _ in chat_stream(
            [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": USER_TMPL.format(context=ctx, question=q)},
            ],
            temperature=0.0,
            max_tokens=800,
        ):
            if first is None:
                first = time.perf_counter()
                ttft = (first - t0) * 1000          # 从请求开始算首字
        t_gen = time.perf_counter() - t
        refused = False

    return {
        "q": q,
        "embed": t_embed * 1000,
        "vector": t_vec * 1000,
        "exact": t_ex * 1000,
        "keyword": t_kw * 1000,
        "rerank": t_rerank * 1000,
        "gen": t_gen * 1000,
        "ttft": ttft,
        "total": (time.perf_counter() - t0) * 1000,
        "refused": refused,
    }


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(len(xs) * p) - 1))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--topk", type=int, default=5)
    args = ap.parse_args()

    items = [json.loads(l) for l in QUESTIONS.open(encoding="utf-8") if l.strip()]
    items = [i for i in items if i["gold_ids"]][: args.n]

    rows = []
    for i, it in enumerate(items, 1):
        r = timed_pipeline(it["q"], args.topk)
        rows.append(r)
        print(f"  [{i}/{len(items)}] {r['total']:6.0f}ms  "
              f"(gen {r['gen']:5.0f} / rerank {r['rerank']:5.0f} / vec {r['vector']:4.0f})  {it['q'][:32]}")

    stages = ["embed", "vector", "exact", "keyword", "rerank", "gen", "ttft", "total"]
    print("\n" + "=" * 68)
    print(f"{'阶段':<10}{'中位':>9}{'P90':>9}{'P95':>9}{'最大':>10}{'占比':>9}")
    print("-" * 68)
    tot = statistics.median([r["total"] for r in rows])
    for s in stages:
        vals = [r[s] for r in rows]
        share = (statistics.median(vals) / tot * 100) if tot and s != "total" else 100
        print(f"{s:<10}{statistics.median(vals):>8.0f}ms{pct(vals, .9):>8.0f}ms"
              f"{pct(vals, .95):>8.0f}ms{max(vals):>9.0f}ms{share:>8.0f}%")

    # 落盘给 Web 页面用
    perf = {
        "n": len(rows),
        "retrieval": {"p50": round(statistics.median([r["embed"] + r["vector"] + r["exact"]
                                                     + r["keyword"] + r["rerank"] for r in rows])),
                      "p95": round(pct([r["embed"] + r["vector"] + r["exact"] + r["keyword"]
                                        + r["rerank"] for r in rows], .95))},
        "ttft": {"p50": round(statistics.median([r["ttft"] for r in rows])),
                 "p95": round(pct([r["ttft"] for r in rows], .95))},
        "total": {"p50": round(statistics.median([r["total"] for r in rows])),
                  "p95": round(pct([r["total"] for r in rows], .95))},
        "stages": {k: round(statistics.median([r[k] for r in rows]))
                   for k in ("embed", "vector", "exact", "keyword", "rerank", "gen")},
    }
    (ROOT / "eval" / "perf.json").write_text(
        json.dumps(perf, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n已写入 eval/perf.json")

    over = [r for r in rows if r["total"] > 3000]
    print(f"\n超过 3s 的请求：{len(over)}/{len(rows)}")
    for r in over:
        print(f"  {r['total']:6.0f}ms  gen={r['gen']:5.0f}  {r['q'][:40]}")


if __name__ == "__main__":
    main()

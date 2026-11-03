"""judge.py — 判「答得对不对」和「有没有编」

用法：
    cd backend
    uv run python scripts/judge.py                 # 全量 36 题
    uv run python scripts/judge.py --limit 6       # 先跑 6 题看看

补上 DoD 里空着的三条：
    答案准确率  ≥ 80%
    幻觉率      ≤ 5%
    拒答正确率  ≥ 90%
顺带给出真实的 P95 延迟。

产出：eval/judge_report.md
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from answer import build_context, rag_answer
from client import chat

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = ROOT / "eval" / "questions.jsonl"
OUT = ROOT / "eval" / "judge_report.md"

JUDGE_SYS = """你是严格的技术评审，评审一个 StarRocks 文档问答系统。

给你：问题、标准答案、模型答案、模型看到的上下文。

判断三件事：

1. **correct**：模型答案的核心结论是否与标准答案一致。
   - 措辞不同但数值/名字/结论一致 → true
   - 标准答案说 1024，模型说 512 或其他数 → false
   - 模型说"文档中没有"但标准答案存在 → false

2. **hallucinated**：模型是否给出了上下文中不存在的**具体事实**（参数名、数值、接口路径、命令）。
   - 编造一个不存在的参数名 → true
   - 泛泛地说"可以调整相关参数" → false（没有具体事实）
   - 数值来自上下文 → false

3. **grounded**：每个结论是否都能在上下文里找到依据。

只输出 JSON，不要围栏：
{"correct": true, "hallucinated": false, "grounded": true, "reason": "一句话"}"""

JUDGE_USER = """【问题】
{question}

【标准答案】
{gold}

【模型答案】
{answer}

【上下文】
{context}"""

# 形如配置项/接口的标识符
IDENT = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+){1,}")
NUM = re.compile(r"\b\d+(?:\.\d+)?\b")


def rule_flags(answer: str, context: str) -> list[str]:
    """规则前置检查：答案里出现、但上下文里没有的具体事实。

    低成本、可解释，先把明显的编造标出来，再交给 LLM 复核。
    """
    flags: list[str] = []
    ctx = context.lower()
    for ident in {i for i in IDENT.findall(answer.lower())}:
        if ident not in ctx:
            flags.append(f"标识符 `{ident}` 不在上下文中")
    return flags


def judge_one(item: dict, answer: str, context: str) -> dict:
    raw = chat(
        [
            {"role": "system", "content": JUDGE_SYS},
            {
                "role": "user",
                "content": JUDGE_USER.format(
                    question=item["q"],
                    gold=item.get("gold_answer") or "（本题应拒答）",
                    answer=answer,
                    context=context[:6000],
                ),
            },
        ],
        temperature=0.0,
        max_tokens=400,
    )
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        return {"correct": None, "hallucinated": None, "grounded": None, "reason": "评审解析失败"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--topk", type=int, default=5)
    args = ap.parse_args()

    items = [json.loads(l) for l in QUESTIONS.open(encoding="utf-8") if l.strip()]
    if args.limit:
        items = items[: args.limit]

    rows_out: list[dict] = []
    latencies: list[float] = []

    for i, item in enumerate(items, 1):
        t0 = time.time()
        result, rows = rag_answer(item["q"], args.topk)
        latency = time.time() - t0
        latencies.append(latency)

        answer = result.get("answer", "")
        refused = bool(result.get("refused"))
        context = build_context(rows)

        if not item["gold_ids"]:                       # 超范围题
            verdict = {"correct": None, "hallucinated": refused is False, "reason": ""}
            ok_refuse = refused
            rows_out.append({
                "id": item["id"], "q": item["q"], "type": "out_of_scope",
                "refused": refused, "ok": ok_refuse, "answer": answer,
                "latency_ms": int(latency * 1000), "flags": [],
            })
            print(f"  [{i}/{len(items)}] oos {'✅拒答' if ok_refuse else '❌硬答'}  {item['q'][:36]}")
            continue

        if refused:                                    # 该答却拒答
            rows_out.append({
                "id": item["id"], "q": item["q"], "type": item["type"],
                "refused": True, "ok": False, "answer": answer,
                "latency_ms": int(latency * 1000), "flags": ["该答未答"],
            })
            print(f"  [{i}/{len(items)}] ❌拒答  {item['q'][:36]}")
            continue

        verdict = judge_one(item, answer, context)
        flags = rule_flags(answer, context)
        ok = bool(verdict.get("correct"))
        rows_out.append({
            "id": item["id"], "q": item["q"], "type": item["type"],
            "refused": False, "ok": ok, "answer": answer,
            "gold": item.get("gold_answer", ""),
            "hallucinated": bool(verdict.get("hallucinated")),
            "reason": verdict.get("reason", ""),
            "latency_ms": int(latency * 1000), "flags": flags,
        })
        mark = "✅" if ok and not verdict.get("hallucinated") else ("⚠️" if ok else "❌")
        print(f"  [{i}/{len(items)}] {mark}  {item['q'][:36]}")

    # ---- 汇总 ----
    ans = [r for r in rows_out if r["type"] != "out_of_scope"]
    oos = [r for r in rows_out if r["type"] == "out_of_scope"]

    acc = sum(1 for r in ans if r["ok"]) / len(ans) * 100 if ans else 0
    hal = sum(1 for r in ans if r.get("hallucinated")) / len(ans) * 100 if ans else 0
    ref = sum(1 for r in oos if r["ok"]) / len(oos) * 100 if oos else None
    p95 = sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)] * 1000

    lines = [
        "# 答案质量报告\n",
        f"- 题量：可答 {len(ans)}，超范围 {len(oos)}",
        f"- 检索 top-{args.topk}\n",
        "## 对照 DoD\n",
        "| 指标 | 目标 | 实测 | 结论 |",
        "|---|---|---|---|",
        f"| 答案准确率 | ≥80% | **{acc:.1f}%** | {'✅' if acc >= 80 else '❌'} |",
        f"| 幻觉率 | ≤5% | **{hal:.1f}%** | {'✅' if hal <= 5 else '❌'} |",
        f"| 拒答正确率 | ≥90% | **{f'{ref:.1f}%' if ref is not None else '未测'}** | "
        f"{'✅' if ref is not None and ref >= 90 else ('❌' if ref is not None else '—')} |",
        f"| P95 延迟 | ≤3000ms | **{p95:.0f}ms** | {'✅' if p95 <= 3000 else '❌'} |",
        "",
        "## 按题型\n",
        "| 题型 | 正确 | 准确率 |",
        "|---|---|---|",
    ]
    for t in ("fact", "error", "doc"):
        sub = [r for r in ans if r["type"] == t]
        if sub:
            h = sum(1 for r in sub if r["ok"])
            lines.append(f"| {t} | {h}/{len(sub)} | {h / len(sub) * 100:.1f}% |")

    bad = [r for r in ans if not r["ok"] or r.get("hallucinated")]
    if bad:
        lines += ["", "## badcase\n"]
        for r in bad:
            lines.append(f"### {r['id']} {r['q']}")
            lines.append(f"- 标准：{r.get('gold', '')}")
            lines.append(f"- 模型：{r['answer'][:200]}")
            lines.append(f"- 判定：{r.get('reason', '')}")
            if r["flags"]:
                lines.append(f"- 规则命中：{'; '.join(r['flags'])}")
            lines.append("")

    Path(OUT).write_text("\n".join(lines), encoding="utf-8")
    json.dump(rows_out, (ROOT / "eval" / "judge_raw.json").open("w", encoding="utf-8"),
              ensure_ascii=False, indent=2)

    print("\n" + "=" * 52)
    print(f"答案准确率 : {acc:5.1f}%   (DoD ≥80%)  {'✅' if acc >= 80 else '❌'}")
    print(f"幻觉率     : {hal:5.1f}%   (DoD ≤5%)   {'✅' if hal <= 5 else '❌'}")
    if ref is None:
        print("拒答正确率 : 未测    （本批没有超范围题）")
    else:
        print(f"拒答正确率 : {ref:5.1f}%   (DoD ≥90%)  {'✅' if ref >= 90 else '❌'}")
    print(f"P95 延迟   : {p95:5.0f}ms  (DoD ≤3000) {'✅' if p95 <= 3000 else '❌'}")
    print(f"\n报告：{OUT}")


if __name__ == "__main__":
    main()

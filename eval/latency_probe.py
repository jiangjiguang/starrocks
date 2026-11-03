"""latency_probe.py — 分阶段拆解一次 RAG 请求的耗时

目的：P95 只有总时长，看不出钱花在哪。这个脚本把一次请求切成 5 段，
      每段单独计时，并记录 LLM 的 prompt/completion token 数。

用法：
    .venv/bin/python eval/latency_probe.py            # 默认 6 题 × 2 轮
    .venv/bin/python eval/latency_probe.py --rounds 3
"""

from __future__ import annotations

import argparse
import json
import os
import statistics as st
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND / "scripts"))

import httpx

from client import EMBED_KEY, LLM_BASE, LLM_KEY, LLM_MODEL, embed_one, rerank
from db import connect
from retrieve import KEY_PATTERN, exact_search, keyword_search, merge, vector_search

CANDIDATES = 20
HARD_DISTANCE_CUTOFF = 0.60
TOPK = 5

SYSTEM = """你是 StarRocks 3.3 的文档助手，服务对象是运维人员。

铁律：
1. **只能**依据【上下文】回答，不得使用你自己的知识补充
2. 每个结论后面标注出处编号，格式 [1] [2]
3. 上下文里没有的，直接说"文档中没有找到相关内容"，**不要推测、不要猜**
4. 上下文不足以回答时，refused 设为 true，并说明缺什么信息
5. 配置项问题要给出：参数名、默认值（上下文有则给）
6. 回答简洁，不要复述问题，不要客套
7. **拒答时，理由不超过两句话**

只输出 JSON，不要 markdown 围栏：
{"answer": "...", "citations": [1, 2], "refused": false, "reason": ""}"""

USER_TMPL = """【上下文】
{context}

【问题】
{question}"""


def build_context(rows: list[dict]) -> str:
    parts = [f"[{i}] 来源：{r['section']}\n{r['text']}" for i, r in enumerate(rows, 1)]
    return "\n\n---\n\n".join(parts)


def llm_call(messages: list[dict], max_tokens: int = 800) -> tuple[str, dict, float]:
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": 0.0,
        "max_tokens": max_tokens,
        "enable_thinking": False,
    }
    t0 = time.perf_counter()
    with httpx.Client(timeout=120) as c:
        r = c.post(
            f"{LLM_BASE}/chat/completions",
            headers={"Authorization": f"Bearer {LLM_KEY}", "Content-Type": "application/json"},
            json=payload,
        )
    dt = (time.perf_counter() - t0) * 1000
    r.raise_for_status()
    data = r.json()
    return data["choices"][0]["message"]["content"], data.get("usage", {}), dt


def probe(question: str) -> dict:
    out: dict = {"q": question}

    t0 = time.perf_counter()
    qv = embed_one(question)
    out["embed_ms"] = (time.perf_counter() - t0) * 1000

    t0 = time.perf_counter()
    vec_rows = vector_search(qv, CANDIDATES, None)
    out["vector_ms"] = (time.perf_counter() - t0) * 1000

    tokens = list(dict.fromkeys(KEY_PATTERN.findall(question)))
    t0 = time.perf_counter()
    exact_rows = exact_search(tokens, TOPK * 2, None) if tokens else []
    kw_rows = keyword_search(tokens, TOPK * 2, None) if tokens else []
    out["keyword_ms"] = (time.perf_counter() - t0) * 1000

    merged = merge(kw_rows, vec_rows, CANDIDATES, exact_rows)
    out["n_candidates"] = len(merged)

    if not merged or merged[0]["distance"] > HARD_DISTANCE_CUTOFF:
        out.update(short_circuit=True, rerank_ms=0.0, llm_ms=0.0, total_ms=out["embed_ms"] + out["vector_ms"] + out["keyword_ms"])
        return out

    t0 = time.perf_counter()
    scored = rerank(question, [r["text"] for r in merged], top_n=TOPK)
    out["rerank_ms"] = (time.perf_counter() - t0) * 1000

    rows = [merged[i] for i, _ in scored]
    context = build_context(rows)
    out["context_chars"] = len(context)
    out["rerank_doc_chars"] = sum(len(r["text"]) for r in merged)

    _, usage, llm_ms = llm_call(
        [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": USER_TMPL.format(context=context, question=question)},
        ]
    )
    out["llm_ms"] = llm_ms
    out["prompt_tokens"] = usage.get("prompt_tokens")
    out["completion_tokens"] = usage.get("completion_tokens")

    out["total_ms"] = (
        out["embed_ms"] + out["vector_ms"] + out["keyword_ms"] + out["rerank_ms"] + out["llm_ms"]
    )
    out["short_circuit"] = False
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", type=int, default=2)
    args = ap.parse_args()

    qs = [json.loads(l) for l in (Path(__file__).parent / "questions.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    picked = []
    for want in ("fact", "fact", "error", "doc", "out_of_scope", "out_of_scope"):
        for q in qs:
            if q["type"] == want and q not in picked:
                picked.append(q)
                break

    print(f"探针：{len(picked)} 题 × {args.rounds} 轮\n", flush=True)
    results: list[dict] = []
    for rnd in range(args.rounds):
        for q in picked:
            try:
                r = probe(q["q"])
                r["type"] = q["type"]
                r["id"] = q["id"]
                results.append(r)
                print(
                    f"[{rnd + 1}] {q['id']} {q['type']:<13} "
                    f"embed {r['embed_ms']:6.0f} vec {r['vector_ms']:5.0f} kw {r['keyword_ms']:5.0f} "
                    f"rr {r['rerank_ms']:6.0f} llm {r['llm_ms']:7.0f} | "
                    f"tot {r['total_ms']:7.0f}  pt={r.get('prompt_tokens')} ct={r.get('completion_tokens')}",
                    flush=True,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"[{rnd + 1}] {q['id']} FAILED: {type(exc).__name__}: {str(exc)[:120]}", flush=True)

    (Path(__file__).parent / "latency_probe.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
    )

    served = [r for r in results if not r.get("short_circuit")]
    print(f"\n=== 有效样本 {len(served)}（另有 {len(results) - len(served)} 条短路面）===")
    for stage in ("embed_ms", "vector_ms", "keyword_ms", "rerank_ms", "llm_ms", "total_ms"):
        vals = [r[stage] for r in served]
        if not vals:
            continue
        print(
            f"{stage:<12} median {st.median(vals):7.0f}  mean {st.mean(vals):7.0f}  "
            f"max {max(vals):7.0f}  占比 {st.median(vals) / st.median([r['total_ms'] for r in served]) * 100:5.1f}%"
        )
    pt = [r["prompt_tokens"] for r in served if r.get("prompt_tokens")]
    ct = [r["completion_tokens"] for r in served if r.get("completion_tokens")]
    if pt:
        print(f"prompt_tokens   median {st.median(pt):.0f}  max {max(pt)}")
    if ct:
        print(f"completion_tok  median {st.median(ct):.0f}  max {max(ct)}")
        tot = st.median([r["total_ms"] for r in served])
        print(f"输出速度        约 {st.median(ct) / (st.median([r['llm_ms'] for r in served]) / 1000):.1f} tok/s")


if __name__ == "__main__":
    main()

"""answer.py — 检索 ＋ 生成（RAG 的最后一环）

用法：
    uv run python scripts/answer.py "日志文件最大能有多大"
    uv run python scripts/answer.py "错误码 1347 是什么" --topk 3
    uv run python scripts/answer.py "..." --json     # 机器可读输出

它做的事：
    1. 检索 top-k（复用 retrieve.py 的三层融合）
    2. 拼成带编号的上下文
    3. 让 DeepSeek 只能依据上下文回答，并标出处
    4. 上下文不够时，明确拒答（而不是瞎编）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from client import chat, embed_one
from retrieve import KEY_PATTERN, exact_search, keyword_search, merge, vector_search

# 硬保险：距离远到这个程度，连模型都不用调
HARD_DISTANCE_CUTOFF = 0.60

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


def strip_json(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def retrieve(question: str, topk: int) -> list[dict]:
    qv = embed_one(question)
    rows = vector_search(qv, topk * 2, None)
    tokens = list(dict.fromkeys(KEY_PATTERN.findall(question)))
    if tokens:
        rows = merge(
            keyword_search(tokens, topk, None),
            rows,
            topk,
            exact_search(tokens, topk, None),
        )
    else:
        rows = rows[:topk]
    return rows


def build_context(rows: list[dict]) -> str:
    parts = []
    for i, r in enumerate(rows, 1):
        parts.append(f"[{i}] 来源：{r['section']}\n{r['text']}")
    return "\n\n---\n\n".join(parts)


def rag_answer(question: str, topk: int = 5) -> tuple[dict, list[dict]]:
    """跑一次完整 RAG，返回 (结构化结果, 检索到的 rows)。"""
    rows = retrieve(question, topk)

    if not rows or rows[0]["distance"] > HARD_DISTANCE_CUTOFF:
        return {
            "answer": "文档中没有找到相关内容。",
            "citations": [],
            "refused": True,
            "reason": "检索结果与问题距离过远",
        }, rows

    context = build_context(rows)
    raw = chat(
        [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": USER_TMPL.format(context=context, question=question)},
        ],
        temperature=0.0,
        max_tokens=800,
    )
    try:
        result = json.loads(strip_json(raw))
    except json.JSONDecodeError:
        result = {"answer": raw, "citations": [], "refused": False, "reason": "解析失败"}
    return result, rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("question")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    t0 = time.time()
    rows = retrieve(args.question, args.topk)
    t_ret = time.time() - t0

    if not rows or rows[0]["distance"] > HARD_DISTANCE_CUTOFF:
        result = {
            "answer": "文档中没有找到相关内容。",
            "citations": [],
            "refused": True,
            "reason": "检索结果与问题距离过远",
        }
        latency = time.time() - t0
    else:
        result, rows = rag_answer(args.question, args.topk)
        latency = time.time() - t0

    if args.json:
        print(json.dumps(
            {
                "question": args.question,
                "answer": result.get("answer", ""),
                "refused": result.get("refused", False),
                "reason": result.get("reason", ""),
                "citations": [
                    {"n": n, **{k: rows[n - 1][k] for k in ("id", "section", "url")}}
                    for n in result.get("citations", [])
                    if 1 <= n <= len(rows)
                ],
                "retrieval_ms": int(t_ret * 1000),
                "total_ms": int(latency * 1000),
            },
            ensure_ascii=False,
            indent=2,
        ))
        return

    # 人类可读
    print(f"\n问题：{args.question}")
    print(f"{'=' * 60}")
    if result.get("refused"):
        print(f"⚠️  拒答：{result.get('answer')}")
        if result.get("reason"):
            print(f"   原因：{result['reason']}")
    else:
        print(result.get("answer"))

    cites = [n for n in result.get("citations", []) if 1 <= n <= len(rows)]
    if cites:
        print(f"\n出处：")
        for n in cites:
            r = rows[n - 1]
            print(f"  [{n}] {r['id']}")
            print(f"      {r['section']}")
            if r.get("url"):
                print(f"      {r['url']}")

    print(f"\n检索 {t_ret * 1000:.0f} ms ｜ 总计 {latency * 1000:.0f} ms ｜ top-{args.topk}")


if __name__ == "__main__":
    main()

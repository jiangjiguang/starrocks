"""make_eval.py — 生成评测集草稿

思路：从已切好的 chunk 里分层抽样，让 LLM 逆推出"运维人员会问的问题"，
再由你人工删改。比纯手写快，也比凭空想象更贴近真实提问。

用法：
    cd backend
    uv run python scripts/make_eval.py                 # 默认 18+6+6+6 = 36 题
    uv run python scripts/make_eval.py --n-config 10 --n-oot 4

产出：
    eval/questions.jsonl

每条：
    {"id": "q001", "q": "...", "type": "fact|error|doc|out_of_scope",
     "gold_ids": ["cfg:fe:xxx"], "gold_answer": "...", "leak": false}
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from client import chat

ROOT = Path(__file__).resolve().parents[2]
CHUNKS = ROOT / "data" / "parsed" / "chunks.jsonl"
OUT = ROOT / "eval" / "questions.jsonl"

ASK_PROMPT = """你是 StarRocks 的运维人员。下面是一段官方文档内容，请据此出一道**你会真实问出口**的问题。

文档内容：
---
{text}
---

要求：
1. 用口语化的问法，像个真人在群里问同事，**不要照抄标题**
2. 问题必须能**只靠上面这段内容**回答
3. 标准答案要短：一个数值、一个名字、或一句结论，不超过 30 字
4. {leak_rule}

只输出 JSON，不要任何解释：
{{"question": "...", "answer": "..."}}"""

LEAK_RULE_NO = "问题里**不要出现**参数名/错误码原文，用它的作用来描述（例如问「单个系统日志文件多大切一次」而不是「log_roll_size_mb 是多少」）"
LEAK_RULE_YES = "问题里**可以出现**参数名或错误码原文（模拟用户已经知道名字、只想查值）"

OOT_PROMPT = """下面是 StarRocks 运维文档的覆盖范围：

- 配置项（FE/BE 参数、默认值、是否动态）
- 备份恢复、资源管理、监控告警、扩缩容
- 常见问题（部署、导入、导出、SQL）
- 错误码表

请出 {n} 道 **StarRocks 运维人员真的会问、但这批文档回答不了** 的问题。

要求：
1. 是真实困惑，不是刻意刁难
2. 涉及现场诊断、容量规划、性能调优取舍、成本估算、业务选型等文档不覆盖的领域
3. 每题一句话

只输出 JSON 数组，不要解释：
["问题1", "问题2"]"""


def strip_json(text: str) -> str:
    """去掉 ```json 围栏。"""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    return text.strip()


def ask_one(chunk: dict, leak: bool) -> dict | None:
    prompt = ASK_PROMPT.format(
        text=chunk["text"][:1500],
        leak_rule=LEAK_RULE_YES if leak else LEAK_RULE_NO,
    )
    try:
        raw = chat([{"role": "user", "content": prompt}], temperature=0.7, max_tokens=400)
        obj = json.loads(strip_json(raw))
        q, a = obj["question"].strip(), obj["answer"].strip()
        if not q or not a:
            return None
        return {
            "q": q,
            "type": {"config": "fact", "error_code": "error", "doc": "doc"}[chunk["kind"]],
            "gold_ids": [chunk["id"]],
            "gold_answer": a,
            "leak": leak,
        }
    except Exception as exc:  # noqa: BLE001
        print(f"  ! {chunk['id']} 生成失败: {exc}")
        return None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n-config", type=int, default=18)
    ap.add_argument("--n-error", type=int, default=6)
    ap.add_argument("--n-doc", type=int, default=6)
    ap.add_argument("--n-oot", type=int, default=6)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--clear", action="store_true", help="重头生成（清空已有文件）")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    chunks = [json.loads(l) for l in CHUNKS.open(encoding="utf-8") if l.strip()]

    by_kind: dict[str, list[dict]] = {"config": [], "error_code": [], "doc": []}
    for c in chunks:
        by_kind[c["kind"]].append(c)

    plan = [
        ("config", args.n_config),
        ("error_code", args.n_error),
        ("doc", args.n_doc),
    ]

    items: list[dict] = []
    for kind, n in plan:
        pool = by_kind[kind]
        picked = rng.sample(pool, min(n, len(pool)))
        print(f"\n[{kind}] 抽 {len(picked)} 条")
        for i, c in enumerate(picked, 1):
            leak = (i % 2 == 0)          # 一半带名字、一半不带，模拟真实提问分布
            print(f"  {i}/{len(picked)} {'(带名字)' if leak else '(不带名字)'} {c['id']}")
            item = ask_one(c, leak)
            if item:
                items.append(item)

    # 超范围题
    if args.n_oot:
        print(f"\n[out_of_scope] 生成 {args.n_oot} 条")
        try:
            raw = chat(
                [{"role": "user", "content": OOT_PROMPT.format(n=args.n_oot)}],
                temperature=0.9,
                max_tokens=800,
            )
            for q in json.loads(strip_json(raw)):
                items.append(
                    {
                        "q": q.strip(),
                        "type": "out_of_scope",
                        "gold_ids": [],
                        "gold_answer": "",
                        "leak": False,
                    }
                )
        except Exception as exc:  # noqa: BLE001
            print(f"  ! 超范围题生成失败: {exc}")

    # 编号
    for i, it in enumerate(items, 1):
        it["id"] = f"q{i:03d}"

    OUT.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if args.clear else "a"
    with OUT.open(mode, encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it, ensure_ascii=False) + "\n")

    print(f"\n共生成 {len(items)} 题 → {OUT}")
    print("\n前 3 题预览：")
    for it in items[:3]:
        print(json.dumps(it, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

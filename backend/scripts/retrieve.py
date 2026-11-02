"""retrieve.py — 检索（先不生成，只看召回质量）

用法：
    uv run python scripts/retrieve.py "日志文件最大能有多大"
    uv run python scripts/retrieve.py "错误码 1347 是什么" --topk 3
    uv run python scripts/retrieve.py "backup" --kind doc
    uv run python scripts/retrieve.py "..." --no-hybrid    # 只看纯向量

为什么要有"混合"：
    配置项名（log_roll_size_mb）和错误码（1347）是精确键，
    向量检索对它们几乎无能为力（数字没有语义）。
    所以额外抽 query 里的标识符/数字，走 ILIKE 精确匹配，再与向量结果合并。
"""

from __future__ import annotations

import argparse
import re
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

from client import embed_one, vec_literal
from db import connect

# 从 query 里抽"精确键"：英文标识符 或 连续数字
KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|\b\d{2,5}\b")


def vector_search(query_vec: list[float], topk: int, kind: str | None) -> list[dict]:
    sql = """
        SELECT id, kind, section, source, text,
               embedding <=> %s::vector AS distance
        FROM chunks
        {where}
        ORDER BY distance
        LIMIT %s
    """.format(where="WHERE kind = %s" if kind else "")
    params: list = [vec_literal(query_vec)]
    if kind:
        params.append(kind)
    params.append(topk)

    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"via": "vector"} for row in cur.fetchall()]


def keyword_search(tokens: list[str], topk: int, kind: str | None) -> list[dict]:
    """精确键匹配：text 里出现这个标识符/数字。"""
    if not tokens:
        return []
    cond = " OR ".join(["text ILIKE %s"] * len(tokens))
    sql = f"""
        SELECT id, kind, section, source, text, 0.0::float AS distance
        FROM chunks
        WHERE ({cond}) {"AND kind = %s" if kind else ""}
        LIMIT %s
    """
    params: list = [f"%{t}%" for t in tokens]
    if kind:
        params.append(kind)
    params.append(topk)

    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"via": "keyword"} for row in cur.fetchall()]


def merge(vector_rows: list[dict], keyword_rows: list[dict], topk: int) -> list[dict]:
    """关键词命中优先（精确键），其余按向量距离补位。"""
    seen: set[str] = set()
    out: list[dict] = []
    for r in keyword_rows + vector_rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        out.append(r)
        if len(out) >= topk:
            break
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--kind", choices=["config", "error_code", "doc"])
    ap.add_argument("--no-hybrid", action="store_true")
    args = ap.parse_args()

    print(f"问题：{args.query}\n")

    qv = embed_one(args.query)
    rows = vector_search(qv, args.topk * 2, args.kind)

    tokens: list[str] = []
    if not args.no_hybrid:
        tokens = list(dict.fromkeys(KEY_PATTERN.findall(args.query)))
        if tokens:
            print(f"识别到精确键：{tokens}")
            rows = merge(keyword_search(tokens, args.topk, args.kind), rows, args.topk)
        else:
            rows = rows[: args.topk]
    else:
        rows = rows[: args.topk]

    for i, r in enumerate(rows, 1):
        flag = "★" if r["via"] == "keyword" else " "
        print(f"{flag}[{i}] dist={r['distance']:.4f}  {r['id']}")
        print(f"     {r['section']}")
        preview = r["text"].replace("\n", " ")[:110]
        print(f"     {preview}...\n")


if __name__ == "__main__":
    main()

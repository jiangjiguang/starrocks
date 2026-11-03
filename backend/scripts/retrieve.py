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

from client import embed_one, rerank, vec_literal
from db import connect

# 从 query 里抽"精确键"：英文标识符 或 连续数字
KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|\b\d{2,5}\b")


def vector_search(query_vec: list[float], topk: int, kind: str | None) -> list[dict]:
    sql = """
        SELECT id, kind, section, source, url, text,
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


def exact_search(tokens: list[str], topk: int, kind: str | None) -> list[dict]:
    """精确键命中：参数名 / 错误码 完全等于 query 里的标识符。

    这条路的置信度最高——用户明确说了 log_roll_size_mb，那就是它。
    和 ILIKE 的"包含匹配"分开，是因为后者的噪声大得多。
    """
    if not tokens:
        return []
    sql = f"""
        SELECT id, kind, section, source, url, text, 0.0::float AS distance
        FROM chunks
        WHERE (meta->>'name' = ANY(%s) OR meta->>'code' = ANY(%s))
        {"AND kind = %s" if kind else ""}
        LIMIT %s
    """
    params: list = [tokens, tokens]
    if kind:
        params.append(kind)
    params.append(topk)
    with connect() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return [dict(zip(cols, row)) | {"via": "exact"} for row in cur.fetchall()]


def keyword_search(tokens: list[str], topk: int, kind: str | None) -> list[dict]:
    """精确键匹配：text 里出现这个标识符/数字。"""
    if not tokens:
        return []
    cond = " OR ".join(["text ILIKE %s"] * len(tokens))
    sql = f"""
        SELECT id, kind, section, source, url, text, 0.0::float AS distance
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


def merge(keyword_rows: list[dict], vector_rows: list[dict], topk: int,
          exact_rows: list[dict] | None = None) -> list[dict]:
    """分层融合：精确命中 > 向量召回 > 包含匹配。

    为什么不用 RRF：
        关键词那一路是 `WHERE text ILIKE`, 数据库返回顺序没有语义，
        拿它当"名次"去做 RRF，等于把噪声当信号（实测 top-1 从 86.7% 掉到 63.3%）。

    为什么不用简单拼接：
        把 ILIKE 结果全塞最前面，会让次要匹配挤掉真正的答案
        （实测"带参数名"的召回反而更低）。

    分层是折中：只给"完全相等"这种高置信信号最高优先级，其余交给向量排序。
    """
    out: list[dict] = []
    seen: set[str] = set()

    def take(rows: list[dict]) -> None:
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            out.append(r)

    take(exact_rows or [])
    take(vector_rows)
    take(keyword_rows)
    return out[:topk]


CANDIDATES = 20          # 召回候选数，给 rerank 足够的池子


def search(
    query: str,
    topk: int = 5,
    kind: str | None = None,
    use_rerank: bool = True,
    candidates: int = CANDIDATES,
) -> list[dict]:
    """两阶段检索：召回（向量＋精确键＋包含）→ 重排。

    为什么先召回 20 条再重排：
        召回用的双塔快但粗，20 条里通常 3-5 条真的是对的；
        reranker 贵但细，只让它看这 20 条，性价比最高。
    """
    qv = embed_one(query)
    vec_rows = vector_search(qv, candidates, kind)

    tokens = list(dict.fromkeys(KEY_PATTERN.findall(query)))
    exact_rows: list[dict] = []
    kw_rows: list[dict] = []
    if tokens:
        exact_rows = exact_search(tokens, topk * 2, kind)
        kw_rows = keyword_search(tokens, topk * 2, kind)

    merged = merge(kw_rows, vec_rows, candidates, exact_rows)

    if not use_rerank or len(merged) <= topk:
        return merged[:topk]

    scored = rerank(query, [r["text"] for r in merged], top_n=topk)
    out: list[dict] = []
    for idx, score in scored:
        r = merged[idx]
        out.append({**r, "rerank_score": score})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--topk", type=int, default=5)
    ap.add_argument("--kind", choices=["config", "error_code", "doc"])
    ap.add_argument("--no-rerank", action="store_true")
    args = ap.parse_args()

    print(f"问题：{args.query}\n")
    rows = search(args.query, args.topk, args.kind, use_rerank=not args.no_rerank)
    if not args.no_rerank:
        print("（已重排）\n")

    for i, r in enumerate(rows, 1):
        flag = {"keyword": "★", "exact": "◆"}.get(r["via"], " ")
        score = (
            f"rerank={r['rerank_score']:.3f}"
            if "rerank_score" in r
            else f"dist={r['distance']:.4f}"
        )
        print(f"{flag}[{i}] {score}  {r['id']}")
        print(f"     {r['section']}")
        preview = r["text"].replace("\n", " ")[:110]
        print(f"     {preview}...\n")


if __name__ == "__main__":
    main()

"""load_pg.py — 把 chunks + embeddings 灌进 pgvector

前置：
    brew install postgresql@16 pgvector
    brew services start postgresql@16
    createdb ragkb

用法：
    cd backend
    uv run python scripts/load_pg.py            # 增量前先清空重灌
    uv run python scripts/load_pg.py --recreate # 重建表和索引

环境变量（有默认值，本机开发一般不用改）：
    PGHOST=localhost PGPORT=5432 PGUSER=$USER PGPASSWORD= PGDATABASE=ragkb
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from db import connect

ROOT = Path(__file__).resolve().parents[2]
CHUNKS = ROOT / "data" / "parsed" / "chunks.jsonl"
VECTORS = ROOT / "data" / "parsed" / "embeddings.jsonl"

DIM = int(os.getenv("EMBED_DIM", "1024"))


DDL = f"""
CREATE TABLE IF NOT EXISTS chunks (
    id         text PRIMARY KEY,
    kind       text NOT NULL,
    source     text,
    section    text,
    url        text,
    text       text NOT NULL,
    meta       jsonb,
    embedding  vector({DIM})
);
"""


def load_vectors() -> dict[str, list[float]]:
    """id -> 向量。一次性读进内存（1070 × 1024 × 8 字节 ≈ 9 MB）。"""
    out: dict[str, list[float]] = {}
    with VECTORS.open(encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            rec = json.loads(line)
            out[rec["id"]] = rec["vector"]
    return out


def vec_literal(v: list[float]) -> str:
    """pgvector 的文本输入格式：[0.1,0.2,...]"""
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--recreate", action="store_true", help="先删表再建，索引一并重建")
    args = ap.parse_args()

    chunks = [json.loads(l) for l in CHUNKS.open(encoding="utf-8") if l.strip()]
    vectors = load_vectors()

    missing = [c["id"] for c in chunks if c["id"] not in vectors]
    if missing:
        raise SystemExit(
            f"有 {len(missing)} 个 chunk 没有向量，先跑 embed.py。例如：{missing[:3]}"
        )

    print(f"chunk      : {len(chunks)}")
    print(f"向量       : {len(vectors)}")
    print(f"维度       : {DIM}")
    print(f"数据库     : {os.getenv('PGDATABASE', 'ragkb')}@{os.getenv('PGHOST', 'localhost')}")

    with connect(autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
            print("extension  : vector ✅")

            if args.recreate:
                cur.execute("DROP TABLE IF EXISTS chunks")
                print("旧表       : 已删除")

            cur.execute(DDL)
            print("表         : chunks ✅")

            cur.execute("TRUNCATE chunks")
            print("清空       : 完成")

            rows = [
                (
                    c["id"], c["kind"], c.get("source"), c.get("section"),
                    c.get("url"), c["text"], Jsonb(c.get("meta") or {}),
                    vec_literal(vectors[c["id"]]),
                )
                for c in chunks
            ]

            with cur.copy(
                "COPY chunks (id, kind, source, section, url, text, meta, embedding) FROM STDIN"
            ) as copy:
                for r in rows:
                    copy.write_row(r)

            cur.execute("SELECT count(*) FROM chunks")
            n = cur.fetchone()[0]
            print(f"写入       : {n} 行")

            cur.execute(
                "CREATE INDEX IF NOT EXISTS chunks_embedding_idx "
                "ON chunks USING hnsw (embedding vector_cosine_ops)"
            )
            print("索引       : hnsw (cosine) ✅")

            cur.execute("SELECT pg_size_pretty(pg_total_relation_size('chunks'))")
            print(f"表大小     : {cur.fetchone()[0]}")

    print("\n完成。下一步：retrieve.py")


if __name__ == "__main__":
    main()

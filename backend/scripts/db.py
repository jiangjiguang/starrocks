"""db.py — 数据库连接（给 load_pg / retrieve 共用）

为什么要单独一个文件：
    DSN 字符串里写 `password=`（空值）会让 libpq 把后面的 dbname 一起吞掉，
    表现为“连上了但库名变成用户名”。改用关键字参数就不会有这个问题。
"""

from __future__ import annotations

import os

import psycopg


def connect(autocommit: bool = False) -> psycopg.Connection:
    kwargs: dict[str, object] = {
        "host": os.getenv("PGHOST", "localhost"),
        "port": int(os.getenv("PGPORT", "5432")),
        "user": os.getenv("PGUSER", os.getenv("USER", "postgres")),
        "dbname": os.getenv("PGDATABASE", "ragkb"),
        "connect_timeout": 10,
    }
    password = os.getenv("PGPASSWORD")
    if password:                      # 只在有值时才传
        kwargs["password"] = password
    return psycopg.connect(autocommit=autocommit, **kwargs)

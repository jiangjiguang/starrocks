"""embed.py — 把 chunks.jsonl 变成向量

用法：
    cd backend
    cp .env.example .env      # 填 API Key
    uv run python scripts/embed.py

产物：
    data/parsed/embeddings.jsonl   每行 {"id":..., "vector":[...]}

设计要点：
1. 断点续跑：已算过的 id 会跳过，中断了重跑不浪费钱
2. 批量 32 条一批，失败重试 3 次（指数退避）
3. 只依赖 OpenAI 兼容接口，换厂商只改 .env 里的 base_url
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
IN = ROOT / "data" / "parsed" / "chunks.jsonl"
OUT = ROOT / "data" / "parsed" / "embeddings.jsonl"

def _load_dotenv(path: Path) -> None:
    """极简 .env 加载，避免为了一个变量引入依赖。"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv(Path(__file__).resolve().parents[1] / ".env")

BASE_URL = os.getenv("EMBED_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
API_KEY = os.getenv("EMBED_API_KEY", "")
MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-m3")
DIM = int(os.getenv("EMBED_DIM", "1024"))

BATCH = 32
RETRY = 3


def load_done() -> set[str]:
    """已经算过向量的 id，用于断点续跑。"""
    if not OUT.exists():
        return set()
    done: set[str] = set()
    with OUT.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                done.add(json.loads(line)["id"])
            except (json.JSONDecodeError, KeyError):
                continue
    return done


def embed_batch(texts: list[str]) -> list[list[float]]:
    """调一次接口，返回向量列表。失败指数退避重试。"""
    payload = {"model": MODEL, "input": texts, "encoding_format": "float"}

    for attempt in range(1, RETRY + 1):
        try:
            with httpx.Client(timeout=120) as client:
                resp = client.post(
                    f"{BASE_URL}/embeddings",
                    headers={
                        "Authorization": f"Bearer {API_KEY}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            if resp.status_code == 200:
                data = resp.json()["data"]
                data.sort(key=lambda d: d.get("index", 0))
                return [d["embedding"] for d in data]

            print(f"  ! HTTP {resp.status_code}: {resp.text[:200]}", file=sys.stderr)
            if resp.status_code in (400, 401, 403):
                raise SystemExit("鉴权或参数错误，检查 .env 里的 EMBED_API_KEY / EMBED_MODEL")

        except (httpx.HTTPError, KeyError, json.JSONDecodeError) as exc:
            print(f"  ! 第 {attempt} 次失败: {exc}", file=sys.stderr)

        time.sleep(2 ** attempt)

    raise RuntimeError(f"连续 {RETRY} 次失败，中止")


def main() -> None:
    if not API_KEY:
        raise SystemExit("缺少 EMBED_API_KEY，请在 backend/.env 里配置")

    chunks = [json.loads(line) for line in IN.open(encoding="utf-8") if line.strip()]
    valid = {c["id"] for c in chunks}

    # 切分策略一变，chunk id 就会变；把已失效的向量清掉，避免新旧混在一张表里
    if OUT.exists():
        kept, dropped = [], 0
        for line in OUT.open(encoding="utf-8"):
            if not line.strip():
                continue
            if json.loads(line)["id"] in valid:
                kept.append(line)
            else:
                dropped += 1
        if dropped:
            OUT.write_text("".join(kept), encoding="utf-8")
            print(f"清理失效向量: {dropped} 条")

    done = load_done()
    todo = [c for c in chunks if c["id"] not in done]

    print(f"总 chunk   : {len(chunks)}")
    print(f"已完成     : {len(done)}")
    print(f"待处理     : {len(todo)}")
    print(f"模型       : {MODEL} ({DIM} 维)")
    print(f"接口       : {BASE_URL}")
    print()

    if not todo:
        print("全部已完成，无需处理")
        return

    OUT.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()

    with OUT.open("a", encoding="utf-8") as fh:
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            vectors = embed_batch([c["text"] for c in batch])

            for c, vec in zip(batch, vectors):
                if len(vec) != DIM:
                    raise SystemExit(
                        f"维度不符：{c['id']} 返回 {len(vec)} 维，期望 {DIM}。"
                        f" 请检查 EMBED_DIM 或换模型"
                    )
                fh.write(json.dumps({"id": c["id"], "vector": vec}, ensure_ascii=False) + "\n")

            fh.flush()
            n = min(i + BATCH, len(todo))
            pct = n / len(todo) * 100
            elapsed = time.time() - started
            eta = elapsed / n * (len(todo) - n) if n else 0
            print(f"  {n:>5}/{len(todo)}  {pct:5.1f}%  已用 {elapsed:5.0f}s  预计剩余 {eta:4.0f}s")

    total = time.time() - started
    print(f"\n完成，用时 {total:.0f}s")
    print(f"输出：{OUT}")


if __name__ == "__main__":
    main()

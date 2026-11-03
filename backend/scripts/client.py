"""client.py — 模型调用（embedding ＋ chat）

统一走 OpenAI 兼容协议，换厂商只改 .env：
    EMBED_*  → 向量模型（bge-m3）
    LLM_*    → 生成模型（DeepSeek）
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]          # backend/


def load_dotenv(path: Path | None = None) -> None:
    """极简 .env 加载（不覆盖已有环境变量）。"""
    p = path or (ROOT / ".env")
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()

EMBED_BASE = os.getenv("EMBED_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
EMBED_KEY = os.getenv("EMBED_API_KEY", "")
EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-m3")
EMBED_DIM = int(os.getenv("EMBED_DIM", "1024"))

LLM_BASE = os.getenv("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
LLM_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash")

RERANK_BASE = os.getenv("RERANK_BASE_URL", LLM_BASE).rstrip("/")
RERANK_KEY = os.getenv("RERANK_API_KEY", LLM_KEY)
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-v2-m3")

RETRY = 3


def _post(url: str, key: str, payload: dict, timeout: float = 120) -> dict:
    last: Exception | None = None
    for attempt in range(1, RETRY + 1):
        try:
            with httpx.Client(timeout=timeout) as c:
                r = c.post(
                    url,
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=payload,
                )
            if r.status_code == 200:
                return r.json()
            if r.status_code in (400, 401, 403):
                raise SystemExit(f"鉴权/参数错误 {r.status_code}: {r.text[:300]}")
            last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
        except httpx.HTTPError as exc:
            last = exc
        print(f"  重试 {attempt}/{RETRY}: {last}")
        time.sleep(2 ** attempt)
    raise RuntimeError(f"请求失败：{last}")


def embed_texts(texts: list[str]) -> list[list[float]]:
    data = _post(
        f"{EMBED_BASE}/embeddings",
        EMBED_KEY,
        {"model": EMBED_MODEL, "input": texts, "encoding_format": "float"},
    )
    items = sorted(data["data"], key=lambda d: d.get("index", 0))
    return [d["embedding"] for d in items]


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]


def chat(messages: list[dict], temperature: float = 0.0, max_tokens: int = 1024) -> str:
    payload: dict = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    # RAG 只需要"照着材料写答案"，不需要长链推理。
    # 关掉思考能显著降延迟（实测拒答场景从 7s 降到 2s 级）。
    if os.getenv("LLM_ENABLE_THINKING", "false").lower() in ("false", "0", "no"):
        payload["enable_thinking"] = False

    data = _post(f"{LLM_BASE}/chat/completions", LLM_KEY, payload)
    return data["choices"][0]["message"]["content"]


def rerank(query: str, documents: list[str], top_n: int | None = None) -> list[tuple[int, float]]:
    """交叉编码重排，返回 [(原始下标, 分数)]，按分数降序。

    和 embedding 的区别：
        embedding 把两段文本分别编码、最后算余弦；
        reranker 把 query 和 doc 拼成一个序列过 Transformer，逐 token 交互。
        所以它分得清 "1347" 和 "1047"，而向量距离几乎一样。
    """
    payload: dict = {
        "model": RERANK_MODEL,
        "query": query,
        "documents": documents,
        "return_documents": False,
    }
    if top_n:
        payload["top_n"] = top_n

    data = _post(f"{RERANK_BASE}/rerank", RERANK_KEY, payload)
    return [(it["index"], float(it["relevance_score"])) for it in data["results"]]


def chat_stream(messages: list[dict], temperature: float = 0.0, max_tokens: int = 800):
    """流式生成：逐个 yield 文本增量。

    注意：流式必须走 OpenAI 兼容的 SSE（`data: {...}` 行），
    不能用 _post 的普通请求——那个要等全部生成完才返回，TTFT 等于总时长。
    """
    payload: dict = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if os.getenv("LLM_ENABLE_THINKING", "false").lower() in ("false", "0", "no"):
        payload["enable_thinking"] = False

    headers = {"Authorization": f"Bearer {LLM_KEY}", "Content-Type": "application/json"}
    with httpx.Client(timeout=120) as client:
        with client.stream("POST", f"{LLM_BASE}/chat/completions",
                           headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                body = resp.read().decode("utf-8", "ignore")[:300]
                raise RuntimeError(f"HTTP {resp.status_code}: {body}")

            for line in resp.iter_lines():
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content")
                if piece:
                    yield piece


def vec_literal(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"

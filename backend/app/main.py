"""RAG 演示服务

启动：
    cd backend
    uv run uvicorn app.main:app --reload --port 8000
然后打开 http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]          # rag-knowledge/
SCRIPTS = ROOT / "backend" / "scripts"
EVAL = ROOT / "eval"
STATIC = Path(__file__).resolve().parent / "static"

sys.path.insert(0, str(SCRIPTS))

from answer import HARD_DISTANCE_CUTOFF, build_context, rag_answer  # noqa: E402
from client import chat_stream  # noqa: E402
from retrieve import search  # noqa: E402

STREAM_SYSTEM = """你是 StarRocks 3.3 的文档助手，服务对象是运维人员。

规则：
1. **只能**依据【上下文】回答，不得使用你自己的知识
2. 每个结论后面标注出处编号，格式 [1] [2]
3. 上下文不足以回答时，**只输出一行**：NO_ANSWER: <一句原因>
4. 回答简洁，不要复述问题，不要客套
5. 涉及配置项时给出：名称、默认值（上下文有则给）"""

from .content import build_sections  # noqa: E402

app = FastAPI(title="rag-knowledge", version="0.1.0")

LOG = ROOT / "data" / "logs" / "ask.jsonl"
_log_lock = threading.Lock()
TZ = timezone(timedelta(hours=8))


def log_ask(rec: dict) -> None:
    """追加一条提问记录。JSONL 一行一条，方便直接 tail / grep。"""
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with _log_lock:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_history(limit: int = 100) -> list[dict]:
    if not LOG.exists():
        return []
    lines = [l for l in LOG.read_text(encoding="utf-8").splitlines() if l.strip()]
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


class AskRequest(BaseModel):
    question: str
    topk: int = 5


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def build_metrics() -> dict:
    """把两份评测产物拼成页面要的 DoD 对照表。"""
    recall = _read_json(EVAL / "recall.json")
    raw = _read_json(EVAL / "judge_raw.json")

    dod: list[dict] = []

    if recall:
        dod.append({
            "name": f"召回率@{recall['topk']}",
            "target": "≥ 85%",
            "actual": f"{recall['overall']:.1f}%",
            "value": recall["overall"],
            "pass": recall["overall"] >= 85,
            "note": f"{recall['hits']}/{recall['total']} 题 · {recall['mode']}",
        })

    judge = None
    if raw:
        ans = [r for r in raw if r["type"] != "out_of_scope"]
        oos = [r for r in raw if r["type"] == "out_of_scope"]
        lat = sorted(r["latency_ms"] for r in raw)

        acc = sum(1 for r in ans if r["ok"]) / len(ans) * 100 if ans else 0
        hal = sum(1 for r in ans if r.get("hallucinated")) / len(ans) * 100 if ans else 0
        ref = sum(1 for r in oos if r["ok"]) / len(oos) * 100 if oos else None
        p95 = lat[max(0, int(len(lat) * 0.95) - 1)] if lat else 0

        dod += [
            {"name": "答案准确率", "target": "≥ 80%", "actual": f"{acc:.1f}%",
             "value": acc, "pass": acc >= 80, "note": f"{sum(1 for r in ans if r['ok'])}/{len(ans)} 题"},
            {"name": "幻觉率", "target": "≤ 5%", "actual": f"{hal:.1f}%",
             "value": hal, "pass": hal <= 5, "note": f"{sum(1 for r in ans if r.get('hallucinated'))}/{len(ans)} 题"},
        ]
        if ref is not None:
            dod.append({"name": "拒答正确率", "target": "≥ 90%", "actual": f"{ref:.1f}%",
                        "value": ref, "pass": ref >= 90,
                        "note": f"{sum(1 for r in oos if r['ok'])}/{len(oos)} 道超范围题"})
        # 延迟拆成三条：检索 / 首字 / 总时长（端到端 3s 对含 LLM 生成的系统不合理）
        perf = _read_json(EVAL / "perf.json")
        if perf:
            n = perf.get("n", 0)
            for label, key, target in (
                ("检索 P95", "retrieval", 800),
                ("首字延迟 P95", "ttft", 2500),
                ("总时长 P95", "total", 4000),
            ):
                d = perf.get(key, {})
                v = d.get("p95")
                if v is None:
                    continue
                dod.append({
                    "name": label, "target": f"≤ {target} ms", "actual": f"{v} ms",
                    "value": v, "pass": v <= target,
                    "note": f"P50 {d.get('p50')} ms · {n} 次请求",
                })
        else:
            dod.append({"name": "P95 延迟", "target": "≤ 3000 ms", "actual": f"{p95} ms",
                        "value": p95, "pass": p95 <= 3000, "note": f"{len(lat)} 次请求"})

        judge = {
            "total": len(raw),
            "bad": [
                {"q": r["q"], "type": r["type"], "answer": r["answer"][:300],
                 "reason": r.get("reason", ""), "latency_ms": r["latency_ms"]}
                for r in raw if not r["ok"]
            ],
        }

    return {
        "dod": dod,
        "recall": recall,
        "judge": judge,
        "corpus": _corpus_stats(),
    }


def _corpus_stats() -> dict:
    path = ROOT / "data" / "parsed" / "chunks.jsonl"
    if not path.exists():
        return {}
    kinds: dict[str, int] = {}
    for line in path.open(encoding="utf-8"):
        if line.strip():
            k = json.loads(line)["kind"]
            kinds[k] = kinds.get(k, 0) + 1
    return {"total": sum(kinds.values()), "by_kind": kinds}


@app.get("/api/sections")
def api_sections() -> dict:
    """左侧导航 + 各页内容（目标/数据源/边界/DoD/设计/里程碑/优化列表）。"""
    return {
        "sections": build_sections(),
        "dod": build_metrics()["dod"],
        "corpus": _corpus_stats(),
    }


@app.get("/api/metrics")
def api_metrics() -> dict:
    return build_metrics()


@app.post("/api/ask")
def api_ask(req: AskRequest) -> dict:
    t0 = time.time()
    result, rows = rag_answer(req.question.strip(), req.topk)
    elapsed = int((time.time() - t0) * 1000)

    cites = []
    for n in result.get("citations", []):
        if isinstance(n, int) and 1 <= n <= len(rows):
            r = rows[n - 1]
            cites.append({
                "n": n,
                "id": r["id"],
                "section": r["section"],
                "url": r.get("url", ""),
                "text": r["text"],
                "score": r.get("rerank_score"),
            })

    payload = {
        "question": req.question,
        "answer": result.get("answer", ""),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason", ""),
        "citations": cites,
        "latency_ms": elapsed,
    }

    log_ask({
        "ts": datetime.now(TZ).isoformat(timespec="seconds"),
        "question": req.question,
        "answer": payload["answer"],
        "refused": payload["refused"],
        "reason": payload["reason"],
        "latency_ms": elapsed,
        "topk": req.topk,
        "n_citations": len(cites),
        "citations": [{"id": c["id"], "section": c["section"], "score": c["score"]} for c in cites],
        "top_score": max([c["score"] for c in cites if c["score"] is not None], default=None),
    })

    return payload


@app.get("/api/history")
def api_history(limit: int = 100) -> dict:
    items = read_history(limit)
    total = 0
    if LOG.exists():
        total = sum(1 for _ in LOG.open(encoding="utf-8"))
    return {
        "total": total,
        "items": items,
        "refused": sum(1 for i in items if i.get("refused")),
        "avg_latency": int(sum(i.get("latency_ms", 0) for i in items) / len(items)) if items else 0,
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@app.post("/api/ask_stream")
def api_ask_stream(req: AskRequest):
    """流式问答：边生成边推，前端可以立刻显示第一个字。"""
    question = req.question.strip()

    def gen():
        t0 = time.time()
        rows = search(question, req.topk)
        retrieval_ms = int((time.time() - t0) * 1000)

        yield _sse("meta", {"retrieval_ms": retrieval_ms, "chunks": len(rows)})

        if not rows or rows[0]["distance"] > HARD_DISTANCE_CUTOFF:
            answer = "文档中没有找到相关内容。"
            yield _sse("delta", {"text": answer})
            yield _sse("done", {
                "answer": answer, "refused": True, "citations": [],
                "reason": "检索结果与问题距离过远",
                "retrieval_ms": retrieval_ms, "ttft_ms": retrieval_ms,
                "total_ms": retrieval_ms,
            })
            return

        context = build_context(rows)
        messages = [
            {"role": "system", "content": STREAM_SYSTEM},
            {"role": "user", "content": f"【上下文】\n{context}\n\n【问题】\n{question}"},
        ]

        buf: list[str] = []
        ttft_ms = None
        for piece in chat_stream(messages):
            if ttft_ms is None:
                ttft_ms = int((time.time() - t0) * 1000)
            buf.append(piece)
            yield _sse("delta", {"text": piece})

        answer = "".join(buf).strip()
        total_ms = int((time.time() - t0) * 1000)
        refused = answer.startswith("NO_ANSWER")
        if refused:
            answer = answer.split(":", 1)[-1].strip() or "文档中没有找到相关内容。"

        # 从正文里的 [n] 反解引用
        refs = sorted({int(x) for x in __import__("re").findall(r"\[(\d+)\]", answer)})
        cites = [{"n": n, **{k: rows[n - 1][k] for k in ("id", "section", "url")}}
                 for n in refs if 1 <= n <= len(rows)]

        log_ask({
            "ts": datetime.now(TZ).isoformat(timespec="seconds"),
            "question": question, "answer": answer, "refused": refused,
            "reason": "" if not refused else answer,
            "latency_ms": total_ms, "ttft_ms": ttft_ms or total_ms,
            "retrieval_ms": retrieval_ms,
            "topk": req.topk, "n_citations": len(cites),
            "citations": [{"id": c["id"], "section": c["section"], "score": None} for c in cites],
            "top_score": rows[0].get("rerank_score"),
            "mode": "stream",
        })

        yield _sse("done", {
            "answer": answer, "refused": refused, "citations": cites,
            "retrieval_ms": retrieval_ms, "ttft_ms": ttft_ms or total_ms,
            "total_ms": total_ms,
        })

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")

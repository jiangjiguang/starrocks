"""RAG 演示服务

启动：
    cd backend
    uv run uvicorn app.main:app --reload --port 8000
然后打开 http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]          # rag-knowledge/
SCRIPTS = ROOT / "backend" / "scripts"
EVAL = ROOT / "eval"
STATIC = Path(__file__).resolve().parent / "static"

sys.path.insert(0, str(SCRIPTS))

from answer import rag_answer  # noqa: E402

from .content import build_sections  # noqa: E402

app = FastAPI(title="rag-knowledge", version="0.1.0")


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

    return {
        "question": req.question,
        "answer": result.get("answer", ""),
        "refused": bool(result.get("refused")),
        "reason": result.get("reason", ""),
        "citations": cites,
        "latency_ms": elapsed,
    }


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")

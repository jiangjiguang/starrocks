# rag-knowledge

> 把一堆 StarRocks 官方文档，变成一个**能准确回答、能给出处、查不到就明说**的问答系统。

## 它解决什么问题

运维查 `log_roll_size_mb` 的默认值、查错误码 1347 的含义，要翻几百页文档。

这个系统让它变成一句话的事——而且**答案必须带出处，文档里没有就拒答，不许编**。

## 效果

| 指标 | 目标 | 实测 |
|---|---|---|
| 召回率@5 | ≥ 85% | **100%** |
| 答案准确率 | ≥ 80% | **100%**（30/30） |
| 幻觉率 | ≤ 5% | **0%**（0/30） |
| 拒答正确率 | ≥ 90% | **100%**（6/6） |
| P95 延迟 | ≤ 3 s | 4.4 s ❌ |

评测集 36 题（事实 18 ＋ 错误码 6 ＋ 文档 6 ＋ 超范围 6）。
完整数据见 [docs/03-eval.md](docs/03-eval.md)。

## 架构

```
文档(md) → 解析切分 → 1072 chunk → bge-m3 向量化 → pgvector(HNSW)
                                                          ↓
用户问题 → bge-m3 → 向量召回 20 + 精确键 → bge-reranker 重排 → top-5
                                                          ↓
                                          DeepSeek 生成（强制引用 + 拒答）
```

## 怎么跑

### 1. 准备

```bash
brew install postgresql@17 pgvector
brew services start postgresql@17
createdb ragkb
psql ragkb -c "CREATE EXTENSION IF NOT EXISTS vector;"
```

### 2. 配 key

```bash
cd backend
cp .env.example .env
# 填 EMBED_API_KEY（硅基流动），LLM 复用同一个 key
```

### 3. 建库

```bash
uv run python scripts/ingest.py      # 文档 → chunks.jsonl
uv run python scripts/embed.py       # chunks → 向量
uv run python scripts/load_pg.py --recreate   # 灌进 pgvector
```

### 4. 起服务

```bash
uv run uvicorn app.main:app --reload --port 8000
# 打开 http://127.0.0.1:8000
```

### 5. 评测（可选）

```bash
uv run python scripts/score.py       # 召回率
uv run python scripts/judge.py       # 准确率/幻觉率/拒答率
uv run python scripts/make_eval.py   # 重新生成评测题
```

## 目录

```
rag-knowledge/
├── docs/          需求契约、方案设计、评测报告
├── backend/
│   ├── app/       FastAPI + 单页前端
│   └── scripts/   ingest / embed / load_pg / retrieve / answer / score / judge
├── eval/          评测集与结果
└── data/          解析产物（不入库）
```

## 关键设计

- **一个配置项 = 一个 chunk**：参数信息天然完整，切碎就答不出默认值
- **三层融合检索**：精确键 > 向量 > 包含匹配（简单拼接和 RRF 都试过，实测更差）
- **年假、错误码这类短键必须精确匹配**：向量分不清 1347 和 1047
- **强制 JSON 输出 ＋ 拒答**：宁可说"没有"，不许编
- **关闭 thinking**：RAG 不需要长链推理，P95 从 9.1 s 降到 3.5 s

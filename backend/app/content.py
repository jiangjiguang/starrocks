"""页面内容构建

原则：**能从 docs/ 读的，就不要在代码里再写一遍。**
只有"优化列表"是手工维护的（它还没沉淀成文档）。
"""

from __future__ import annotations

import json
from pathlib import Path

from .md import md_to_html, split_sections

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
EVAL = ROOT / "eval"


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001
        return ""


def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _pick(sections: dict[str, str], *keys: str) -> str:
    for k, v in sections.items():
        if any(key in k for key in keys):
            return v
    return ""


# ---------------------------------------------------------------- 优化列表

FIXED = [
    ("单元格里的废弃参数", "516 个被 `<!-- -->` 注释掉的配置项被当成正文",
     "解析前剔除 HTML 注释", "996 块 → 480 块"),
    ("错误码多义被覆盖", "7 个码有多种含义，按行切会互相覆盖",
     "按码聚合，一个码一块", "找回 19 条信息"),
    ("代码块被切断", "按空行分段把代码劈开，围栏不成对",
     "代码块设为原子块，超长按行切并补围栏", "31 条 → 0 条"),
    ("`# 注释` 误判成标题", "代码块里的 `# 安装` 命中标题正则",
     "扫描时跟踪代码块状态", "修复后 chunk 不再断"),
    ("表格被当噪声丢弃", "过滤器把 markdown 表格误判为 ASCII 图",
     "用分隔行 `|---|` 判定表格，按行装箱并重复表头", "找回 9 KB、3 个块"),
    ("拼接导致排序倒挂", "带参数名的提问反而召回更低",
     "三层融合：精确键 > 向量 > 包含匹配", "召回@1 86.7% → 90%"),
    ("RRF 融合失效", "关键词查询无排序，名次是噪声",
     "改为分层，只给高置信信号最高优先级", "83.3% → 96.7%（分级）"),
    ("延迟 9 秒", "拒答场景触发长链推理",
     "关闭 thinking", "P95 9.1s → 3.5s"),
]

TODO = [
    ("评测集太容易", "题目由 LLM 看着 chunk 生成，用词高度重合",
     "人工改难 10 题，去掉原文词汇、加干扰项", "让召回率数字可信"),
    ("P95 仍超 3 秒", "rerank 增加约 850 ms",
     "候选池 20 → 12 ＋ 结果缓存", "补齐最后一条 DoD"),
    ("只有本地页面", "没有 Docker、没有部署脚本",
     "写 Dockerfile ＋ compose，一键起", "别人能跑起来"),
]


def _optimization_html() -> str:
    rows_fixed = "".join(
        f"<tr><td>{i}</td><td><strong>{t}</strong></td><td>{p}</td><td>{f}</td><td class='ok'>{r}</td></tr>"
        for i, (t, p, f, r) in enumerate(FIXED, 1)
    )
    rows_todo = "".join(
        f"<tr><td>{i}</td><td><strong>{t}</strong></td><td>{p}</td><td>{f}</td><td class='muted'>{r}</td></tr>"
        for i, (t, p, f, r) in enumerate(TODO, 1)
    )
    return f"""
<p>这些不是"计划"，是**实际踩过并修掉的坑**。每一条都有前后对比。</p>
<h3>已修复（8 项）</h3>
<table>
<thead><tr><th>#</th><th>问题</th><th>现象</th><th>修法</th><th>效果</th></tr></thead>
<tbody>{rows_fixed}</tbody>
</table>
<h3>待办（3 项）</h3>
<table>
<thead><tr><th>#</th><th>问题</th><th>现象</th><th>计划</th><th>目标</th></tr></thead>
<tbody>{rows_todo}</tbody>
</table>
<blockquote>面试时最有说服力的不是"我做了什么"，是"我发现了什么、怎么定位、试错了几次"。</blockquote>
"""


# ---------------------------------------------------------------- 组装

def build_sections() -> list[dict]:
    spec = split_sections(_read(DOCS / "00-spec.md"))
    design = split_sections(_read(DOCS / "01-design.md"))

    goal = _pick(spec, "一句话目标", "目标")
    data = _pick(spec, "数据源")
    boundary = _pick(spec, "边界")
    dod = _pick(spec, "DoD", "完成的定义")
    milestone = _pick(spec, "里程碑")

    # 方案设计只取前两节（切分策略、插入一个"关键决策"摘要太重）
    design_bits = []
    for key, body in design.items():
        if any(k in key for k in ("切分策略", "检索与重排", "生成与拒答")):
            design_bits.append(f"## {key}\n\n{body}")
    design_md = "\n\n".join(design_bits) or ""

    return [
        {"id": "ask", "title": "提问", "kind": "ask",
         "desc": "输入问题，看它怎么答"},
        {"id": "goal", "title": "项目目标", "kind": "html",
         "html": md_to_html(goal) or "<p class='muted'>待补充</p>"},
        {"id": "data", "title": "数据源", "kind": "html",
         "html": md_to_html(data) or "<p class='muted'>待补充</p>"},
        {"id": "boundary", "title": "边界", "kind": "html",
         "html": md_to_html(boundary) or "<p class='muted'>待补充</p>"},
        {"id": "dod", "title": "DoD", "kind": "html",
         "html": md_to_html(dod) or "<p class='muted'>待补充</p>"},
        {"id": "design", "title": "方案设计", "kind": "html",
         "html": md_to_html(design_md) or "<p class='muted'>待补充</p>"},
        {"id": "milestone", "title": "里程碑", "kind": "html",
         "html": md_to_html(milestone) or "<p class='muted'>待补充</p>"},
        {"id": "history", "title": "提问记录", "kind": "history",
         "desc": "谁问了什么、答了什么、花了多久"},
        {"id": "optimization", "title": "优化列表", "kind": "html",
         "html": md_to_html(_optimization_html())},
    ]

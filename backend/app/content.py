"""页面内容构建

原则：**能从 docs/ 读的，就不要在代码里再写一遍。**
只有"优化列表"是手工维护的（它还没沉淀成文档）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .arch import arch_svg, latency_svg, timeline_svg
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

def _count_rows(text: str) -> int:
    """数表格数据行：以 `| 数字 |` 开头的行（表头是 `| # |`，分隔行是 `|---|`）。"""
    return len(re.findall(r"^\|\s*\d+\s*\|", text, flags=re.M))


def _optimization_html() -> str:
    """直接读 docs/04-issues.md —— 台账是唯一事实来源，户页面不重复维护。

    标题里的"N 项"和顶部状态条都**自动统计**，避免手写数字和实际条目对不上。
    """
    path = DOCS / "04-issues.md"
    md = _read(path)
    if not md.strip():
        return "<p class='muted'>待补充</p>"

    split_at = md.find("## 二、待解决")
    fixed = _count_rows(md[:split_at]) if split_at > 0 else _count_rows(md)
    todo = _count_rows(md[split_at:]) if split_at > 0 else 0

    md = re.sub(r"## 一、已修复（\d+ 项）", f"## 一、已修复（{fixed} 项）", md)
    md = re.sub(r"## 二、待解决（\d+ 项）", f"## 二、待解决（{todo} 项）", md)

    tz = timezone(timedelta(hours=8))
    updated = datetime.fromtimestamp(path.stat().st_mtime, tz).strftime("%Y-%m-%d")

    bar = (
        '<div class="issue-bar">'
        f'<span>最后更新 <b>{updated}</b></span>'
        '<span class="sep">·</span>'
        f'<span>已修复 <b>{fixed}</b></span>'
        '<span class="sep">·</span>'
        f'<span>待解决 <b>{todo}</b></span>'
        '</div>'
    )
    return bar + md_to_html(md)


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
        {"id": "ask", "group": "演示", "title": "在线问答", "subtitle": "Playground",
         "kind": "ask", "desc": "输入问题，看它怎么答——以及什么时候拒答"},

        {"id": "history", "group": "演示", "title": "查询日志", "subtitle": "Query Logs",
         "kind": "history", "desc": "刚才那些提问的记录：问了什么、答了什么、花了多久"},

        {"id": "goal", "group": "项目", "title": "项目概览", "subtitle": "Overview",
         "kind": "html", "desc": "给谁用、解决什么问题",
         "html": md_to_html(goal) or "<p class='muted'>待补充</p>"},

        {"id": "dod", "group": "项目", "title": "质量评估", "subtitle": "Evaluation",
         "kind": "html", "desc": "验收指标的目标与实测，以及延迟为什么是这个数",
         "html": (md_to_html(dod) or "<p class='muted'>待补充</p>")
                 + latency_svg(_read_json(EVAL / "perf.json"))},

        {"id": "data", "group": "项目", "title": "知识库", "subtitle": "Knowledge Base",
         "kind": "html", "desc": "语料范围、规模、结构与切分依据",
         "html": md_to_html(data) or "<p class='muted'>待补充</p>"},

        {"id": "boundary", "group": "项目", "title": "能力边界", "subtitle": "Scope",
         "kind": "html", "desc": "能答什么、不能答什么、答不了时怎么处理",
         "html": md_to_html(boundary) or "<p class='muted'>待补充</p>"},

        {"id": "design", "group": "工程", "title": "技术方案", "subtitle": "Architecture",
         "kind": "html", "desc": "切分、检索、重排、生成的选型与理由",
         "html": (arch_svg()
                  + timeline_svg(_read_json(EVAL / "perf.json"))
                  + md_to_html(design_md))},

        {"id": "milestone", "group": "工程", "title": "迭代计划", "subtitle": "Roadmap",
         "kind": "html", "desc": "下一步做什么、怎么验收",
         "html": md_to_html(milestone) or "<p class='muted'>待补充</p>"},

        {"id": "optimization", "group": "工程", "title": "问题台账", "subtitle": "Issue Log",
         "kind": "html", "desc": "历史上踩过什么坑、根因、怎么修的",
         "html": _optimization_html()},

    ]

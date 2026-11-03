"""RAG 全链路架构图（内联 SVG）

为什么手写 SVG 而不是引 mermaid / drawio：
    1. 无依赖，一个页面自带
    2. 尺寸、配色、箭头完全可控，能对齐页面的设计语言
    3. 面试时打开就是图，不用等渲染

风格参考 draw.io 的组件图：节点是组件，箭头是数据流，色块区分"离线/在线/生成"。
"""

from __future__ import annotations

FONT = "-apple-system,BlinkMacSystemFont,'PingFang SC','Microsoft YaHei',sans-serif"

NODE_STYLE = {
    "data": ("#ffffff", "#d9dee7"),
    "proc": ("#eef3ff", "#c3d0f0"),
    "store": ("#fff7e8", "#e8cfa4"),
    "out": ("#eaf7ef", "#b6ddc6"),
    "reject": ("#fdecea", "#f0c2bd"),
}

ARROW = "#8f97a6"


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;")
             .replace(">", "&gt;").replace('"', "&quot;"))


def _box(x: int, y: int, w: int, h: int, lines: list[str], kind: str) -> str:
    fill, stroke = NODE_STYLE[kind]
    out = [
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.4"/>'
    ]
    cx = x + w / 2
    n = len(lines)
    if n == 1:
        out.append(f'<text x="{cx}" y="{y + h / 2 + 5}" text-anchor="middle" '
                   f'font-size="13.5" font-weight="600" fill="#1a1d23">{_esc(lines[0])}</text>')
    else:
        base = y + h / 2 - (n - 1) * 8 + 5
        out.append(f'<text x="{cx}" y="{base}" text-anchor="middle" '
                   f'font-size="13" font-weight="600" fill="#1a1d23">{_esc(lines[0])}</text>')
        out.append(f'<text x="{cx}" y="{base + 16}" text-anchor="middle" '
                   f'font-size="11" fill="#6b7280">{_esc(lines[1])}</text>')
    return "".join(out)


def _arrow(pts: list[tuple[int, int]], dashed: bool = False) -> str:
    d = " ".join(
        (f"M{p[0]},{p[1]}" if i == 0 else f"L{p[0]},{p[1]}") for i, p in enumerate(pts)
    )
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    color = "#2d5bff" if dashed else ARROW
    return (f'<path d="{d}" fill="none" stroke="{color}" stroke-width="1.6" '
            f'{dash} marker-end="url(#ah)"/>')


def _band(x: int, y: int, w: int, h: int, title: str, fill: str, label_color: str) -> str:
    return (
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{fill}"/>'
        f'<text x="{x + 18}" y="{y + 24}" font-size="12" font-weight="600" '
        f'letter-spacing="0.5" fill="{label_color}">{_esc(title)}</text>'
    )


def arch_svg() -> str:
    """三段流水线：离线建库 → 在线检索 → 生成。"""
    p: list[str] = []

    p.append('<svg viewBox="0 0 1120 590" width="100%" role="img" '
             'aria-label="RAG 全链路架构" xmlns="http://www.w3.org/2000/svg" '
             f'style="font-family:{FONT}">')
    p.append(
        '<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" '
        'markerWidth="6" markerHeight="6" orient="auto-start-reverse">'
        f'<path d="M0,0 L10,5 L0,10 z" fill="{ARROW}"/></marker></defs>'
    )

    # ---------------- ① 离线建库 ----------------
    p.append(_band(16, 34, 1088, 116, "① 离线建库（一次性，文档变更时重跑）", "#f8f9fb", "#6b7280"))
    p.append(_box(40, 70, 140, 58, ["StarRocks 文档", "64 个 md · 846 KB"], "data"))
    p.append(_box(230, 70, 155, 58, ["解析 · 切分", "表格 / 代码块 原子化"], "proc"))
    p.append(_box(435, 70, 125, 58, ["chunk × 1072", "平均 168 token"], "data"))
    p.append(_box(610, 70, 120, 58, ["bge-m3", "1024 维"], "proc"))
    p.append(_box(780, 70, 175, 58, ["pgvector + HNSW", "1072 行 · 15 MB"], "store"))

    p.append(_arrow([(180, 99), (230, 99)]))
    p.append(_arrow([(385, 99), (435, 99)]))
    p.append(_arrow([(560, 99), (610, 99)]))
    p.append(_arrow([(730, 99), (780, 99)]))

    # ---------------- ② 在线检索 ----------------
    p.append(_band(16, 172, 1088, 196, "② 在线检索（每次提问）", "#f4f7ff", "#4a6cc4"))
    p.append(_box(40, 224, 120, 56, ["用户问题"], "data"))
    p.append(_box(212, 224, 110, 56, ["bge-m3"], "proc"))
    p.append(_box(374, 206, 165, 54, ["向量召回", "top-20"], "proc"))
    p.append(_box(374, 292, 165, 54, ["精确键 / ILIKE", "参数名 · 错误码"], "proc"))
    p.append(_box(600, 240, 150, 58, ["rerank", "top-5"], "proc"))

    p.append(_arrow([(160, 252), (212, 252)]))
    p.append(_arrow([(322, 248), (374, 236)]))
    p.append(_arrow([(322, 258), (374, 315)]))
    p.append(_arrow([(539, 236), (600, 258)]))
    p.append(_arrow([(539, 315), (600, 280)]))

    # 向量库 → 向量召回（跨阶段）
    p.append(_arrow([(867, 128), (867, 160), (456, 160), (456, 206)], dashed=True))

    # ---------------- ③ 生成 ----------------
    p.append(_band(16, 390, 1088, 176, "③ 生成（对照材料写答案，不靠模型记忆）", "#f3fbf6", "#2f7a52"))
    p.append(_box(600, 438, 175, 58, ["拼 prompt", "强制引用 · 允许拒答"], "proc"))
    p.append(_box(815, 438, 125, 58, ["DeepSeek", "V4.1-Flash"], "proc"))
    p.append(_box(980, 438, 105, 58, ["答案 + 出处"], "out"))

    p.append(_arrow([(675, 298), (675, 438)]))
    p.append(_arrow([(775, 467), (815, 467)]))
    p.append(_arrow([(940, 467), (980, 467)]))

    # 拒答分支
    p.append(_box(815, 512, 270, 34, ["检索不足 → 明确拒答，不猜"], "reject"))
    p.append(_arrow([(915, 496), (915, 512)], dashed=True))

    # 第三段左侧留白放注记：成本与上下文规模（面试常问"贵不贵"）
    p.append(
        '<text x="40" y="470" font-size="12.5" font-weight="600" fill="#3b4250">'
        "每次问答的开销</text>"
        '<text x="40" y="492" font-size="11.5" fill="#6b7280">'
        "输入约 1000 token（5 条 chunk）· 输出约 200 token</text>"
        '<text x="40" y="512" font-size="11.5" fill="#6b7280">'
        "约 0.005 元 / 次 · 中位延迟 2.1 秒</text>"
        '<text x="40" y="532" font-size="11.5" fill="#6b7280">'
        "建库一次性：1072 条 embedding，约 6 分钟</text>"
    )

    p.append("</svg>")
    return "".join(p)


# ---------------------------------------------------------------- 延迟分解

def latency_svg(perf: dict) -> str:
    """横向条形图：单次问答的耗时分解 + 流式前后对比。

    数据来自 eval/perf.json（由 scripts/bench.py 产出），不写死。
    """
    if not perf or "stages" not in perf:
        return "<p class='muted'>暂无性能数据，先跑 scripts/bench.py</p>"

    st = perf["stages"]
    ttft = (perf.get("ttft") or {}).get("p50", 0)
    total = (perf.get("total") or {}).get("p50", 0)

    rows = [
        ("LLM 生成", st.get("gen", 0), "#d9534f"),
        ("rerank", st.get("rerank", 0), "#2d5bff"),
        ("问题向量化", st.get("embed", 0), "#5b8def"),
        ("向量检索", st.get("vector", 0), "#8fa3c8"),
        ("关键词检索", st.get("keyword", 0), "#b6c2d6"),
        ("精确键查询", st.get("exact", 0), "#cfd7e3"),
    ]
    total_ms = sum(v for _, v, _ in rows) or 1
    scale = 620 / max(v for _, v, _ in rows)

    W, ROW, X0, TOP = 1000, 42, 200, 74
    p: list[str] = []
    p.append(f'<svg viewBox="0 0 {W} 500" width="100%" role="img" '
             f'aria-label="延迟分解" xmlns="http://www.w3.org/2000/svg" style="font-family:{FONT}">')

    p.append(f'<text x="24" y="34" font-size="14" font-weight="600" fill="#1a1d23">'
             f'单次问答的耗时分解（中位 {total_ms} ms）</text>')
    p.append(f'<text x="24" y="54" font-size="11.5" fill="#6b7280">'
             f'生成占 {st.get("gen", 0) / total_ms * 100:.0f}%——检索优化到 0 也只省 10%</text>')

    for i, (name, val, color) in enumerate(rows):
        y = TOP + i * ROW
        w = max(3, val * scale)
        p.append(f'<text x="{X0 - 14}" y="{y + 19}" text-anchor="end" font-size="12.5" '
                 f'fill="#3b4250">{_esc(name)}</text>')
        p.append(f'<rect x="{X0}" y="{y + 4}" width="{w:.1f}" height="22" rx="4" fill="{color}"/>')
        p.append(f'<text x="{X0 + w + 10}" y="{y + 19}" font-size="12" fill="#6b7280">'
                 f'{val} ms · {val / total_ms * 100:.0f}%</text>')

    # ---- 流式前后 ----
    base = TOP + len(rows) * ROW + 34
    p.append(f'<text x="24" y="{base}" font-size="14" font-weight="600" fill="#1a1d23">'
             f'感知延迟：流式前后</text>')
    p.append(f'<line x1="24" y1="{base + 12}" x2="976" y2="{base + 12}" stroke="#e6e8ec"/>')

    cmp_rows = [
        ("流式前（等全部生成完）", total, "#c7ccd6"),
        ("流式后（首字即显示）", ttft, "#0f9d58"),
    ]
    cscale = 620 / max(total or 1, 1)
    for i, (name, val, color) in enumerate(cmp_rows):
        y = base + 34 + i * ROW
        w = max(3, val * cscale)
        p.append(f'<text x="{X0 - 14}" y="{y + 19}" text-anchor="end" font-size="12.5" '
                 f'fill="#3b4250">{_esc(name)}</text>')
        p.append(f'<rect x="{X0}" y="{y + 4}" width="{w:.1f}" height="22" rx="4" fill="{color}"/>')
        p.append(f'<text x="{X0 + w + 10}" y="{y + 19}" font-size="12" fill="#6b7280">{val} ms</text>')

    p.append("</svg>")
    return "".join(p)


def timeline_svg(perf: dict) -> str:
    """瀑布式时序图：从按下回车到看见第一个字，每步占多久。"""
    if not perf or "stages" not in perf:
        return ""

    st = perf["stages"]
    ttft = (perf.get("ttft") or {}).get("p50", 0)
    embed, vec, ex, kw, rr, gen = (st.get("embed", 0), st.get("vector", 0), st.get("exact", 0),
                                   st.get("keyword", 0), st.get("rerank", 0), st.get("gen", 0))
    retrieval = embed + vec + ex + kw + rr
    total = max(retrieval + gen, ttft)

    X0, X1 = 190, 892
    scale = (X1 - X0) / total
    ROW, TOP = 42, 92
    W = 1000

    def tx(ms: float) -> float:
        return X0 + ms * scale

    p: list[str] = []
    p.append(f'<svg viewBox="0 0 {W} 430" width="100%" role="img" aria-label="单次请求时序" '
             f'xmlns="http://www.w3.org/2000/svg" style="font-family:{FONT}">')
    p.append(f'<defs><marker id="ah2" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
             f'markerHeight="6" orient="auto-start-reverse">'
             f'<path d="M0,0 L10,5 L0,10 z" fill="#0f9d58"/></marker></defs>')

    p.append(f'<text x="24" y="30" font-size="14" font-weight="600" fill="#1a1d23">'
             f'单次请求时序：从按下回车到看见第一个字</text>')
    p.append(f'<text x="24" y="50" font-size="11.5" fill="#6b7280">'
             f'检索共 {retrieval} ms，生成首字再花 {ttft - retrieval} ms——'
             f'用户在第 {ttft} ms 看到第一个字</text>')

    # 时间轴
    for t in range(0, int(total) + 1, 400):
        x = tx(t)
        p.append(f'<line x1="{x:.1f}" y1="74" x2="{x:.1f}" y2="{TOP + 5 * ROW - 8}" '
                 f'stroke="#eef0f4"/>')
        p.append(f'<text x="{x:.1f}" y="84" text-anchor="middle" font-size="10.5" '
                 f'fill="#9aa1ad">{t}</text>')

    rows = [
        ("① 问题向量化", 0, embed, "#5b8def"),
        ("② 向量检索", embed, vec, "#8fa3c8"),
        ("③ 精确键 + 关键词", embed + vec, ex + kw, "#b6c2d6"),
        ("④ rerank", embed + vec + ex + kw, rr, "#2d5bff"),
        ("⑤ 生成", retrieval, gen, "#d9534f"),
    ]

    for i, (name, start, dur, color) in enumerate(rows):
        y = TOP + i * ROW
        x1, x2 = tx(start), tx(start + max(dur, 6))
        p.append(f'<text x="{X0 - 14}" y="{y + 19}" text-anchor="end" font-size="12.5" '
                 f'fill="#3b4250">{_esc(name)}</text>')
        p.append(f'<rect x="{x1:.1f}" y="{y + 4}" width="{max(3, x2 - x1):.1f}" height="22" '
                 f'rx="4" fill="{color}"/>')
        if i == len(rows) - 1:      # 最后一条：数字写进条内，外面没空间了
            p.append(f'<text x="{x2 - 10:.1f}" y="{y + 19}" text-anchor="end" '
                     f'font-size="11.5" font-weight="600" fill="#ffffff">{dur} ms</text>')
        else:
            p.append(f'<text x="{x2 + 9:.1f}" y="{y + 19}" font-size="11.5" fill="#6b7280">'
                     f'{dur} ms</text>')

    # 首字竖线
    hx = tx(ttft)
    p.append(f'<line x1="{hx:.1f}" y1="74" x2="{hx:.1f}" y2="{TOP + 5 * ROW + 2}" '
             f'stroke="#0f9d58" stroke-width="1.6" stroke-dasharray="5 4" marker-end="url(#ah2)"/>')
    p.append(f'<text x="{hx + 8:.1f}" y="{TOP + 5 * ROW + 18}" font-size="11.5" '
             f'font-weight="600" fill="#0f9d58">首字 {ttft} ms</text>')

    # 结束标记
    ex_ = tx(total)
    p.append(f'<line x1="{ex_:.1f}" y1="74" x2="{ex_:.1f}" y2="{TOP + 5 * ROW - 8}" '
             f'stroke="#c7ccd6" stroke-dasharray="4 4"/>')
    p.append(f'<text x="{ex_ - 6:.1f}" y="{TOP + 5 * ROW + 18}" text-anchor="end" '
             f'font-size="11.5" fill="#6b7280">结束 {total} ms</text>')

    p.append("</svg>")
    return "".join(p)

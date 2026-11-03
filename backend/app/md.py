"""极简 markdown → HTML

只支持文档里实际用到的语法：标题、表格、列表、粗体、行内代码、引用、复选框。
不引第三方依赖——一个文件、一百行，够用且能当场讲清楚。
"""

from __future__ import annotations

import html
import re

TABLE_SEP = re.compile(r"^\|[\s:|-]+\|\s*$")
BOLD = re.compile(r"\*\*(.+?)\*\*")
CODE = re.compile(r"`([^`]+)`")
LINK = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")


def inline(s: str) -> str:
    """行内元素：先转义，再替换标记，避免 XSS。"""
    s = html.escape(s, quote=False)
    s = CODE.sub(lambda m: f"<code>{m.group(1)}</code>", s)
    s = BOLD.sub(lambda m: f"<strong>{m.group(1)}</strong>", s)
    s = LINK.sub(lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noreferrer">{m.group(1)}</a>', s)
    return s


SENTINEL = "\u0001"


def _split_row(row: str) -> list[str]:
    """按 | 切单元格，但要放过转义的 \\|（表格里写代码时会用到）。"""
    r = row.strip()
    if r.startswith("|"):
        r = r[1:]
    if r.endswith("|"):
        r = r[:-1]
    r = r.replace("\\|", SENTINEL)
    return [c.replace(SENTINEL, "|").strip() for c in r.split("|")]


def _table(rows: list[str]) -> str:
    head = _split_row(rows[0])
    body = [_split_row(r) for r in rows[2:]]

    out = ["<table><thead><tr>"]
    out += [f"<th>{inline(c)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for row in body:
        out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def md_to_html(text: str) -> str:
    # 去掉 HTML 注释（spec 里用它们写"收窄说明"，不该显示在页面上）
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    list_mode: str | None = None

    def close_list() -> None:
        nonlocal list_mode
        if list_mode:
            out.append(f"</{list_mode}>")
            list_mode = None

    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        stripped = line.strip()

        # 表格
        if stripped.startswith("|") and i + 1 < len(lines) and TABLE_SEP.match(lines[i + 1].strip()):
            close_list()
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            out.append(_table(block))
            continue

        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if m:
            close_list()
            lvl = min(len(m.group(1)) + 1, 5)   # h1 留给页面标题，正文从 h2 起
            out.append(f"<h{lvl}>{inline(m.group(2))}</h{lvl}>")
            i += 1
            continue

        # 引用
        if stripped.startswith(">"):
            close_list()
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip().lstrip(">").strip())
                i += 1
            out.append(f"<blockquote>{inline(' '.join(buf))}</blockquote>")
            continue

        # 复选框 / 无序列表
        m = re.match(r"^[-*]\s+\[([ xX])\]\s+(.*)$", stripped)
        if m:
            if list_mode != "ul":
                close_list()
                out.append('<ul class="check">')
                list_mode = "ul"
            mark = "☑" if m.group(1).lower() == "x" else "☐"
            out.append(f'<li><span class="box">{mark}</span>{inline(m.group(2))}</li>')
            i += 1
            continue

        if re.match(r"^[-*]\s+", stripped):
            if list_mode != "ul":
                close_list()
                out.append("<ul>")
                list_mode = "ul"
            out.append(f"<li>{inline(re.sub(r'^[-*]\s+', '', stripped))}</li>")
            i += 1
            continue

        if re.match(r"^\d+\.\s+", stripped):
            if list_mode != "ol":
                close_list()
                out.append("<ol>")
                list_mode = "ol"
            out.append(f"<li>{inline(re.sub(r'^\d+\.\s+', '', stripped))}</li>")
            i += 1
            continue

        # 分隔线：页面已经有卡片分隔，不需要再画一条
        if re.fullmatch(r"[-*_]{3,}", stripped):
            close_list()
            i += 1
            continue

        # 空行
        if not stripped:
            close_list()
            i += 1
            continue

        # 普通段落（合并连续非空行）
        close_list()
        buf = [stripped]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(
            r"^(#{1,4}\s|\||>|[-*]\s|\d+\.\s)", lines[i].strip()
        ):
            buf.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(buf))}</p>")

    close_list()
    return "\n".join(out)


def split_sections(md: str) -> dict[str, str]:
    """按 `## ` 切分，返回 {标题: 正文}。"""
    parts = re.split(r"^##\s+", md, flags=re.M)
    out: dict[str, str] = {}
    for p in parts[1:]:
        title, _, body = p.partition("\n")
        out[title.strip()] = body.strip()
    return out

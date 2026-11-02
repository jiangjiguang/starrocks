"""ingest.py — 把 StarRocks 文档解析成 chunks.jsonl

用法：
    cd backend
    uv run python scripts/ingest.py

产出：
    data/parsed/chunks.jsonl   每行一个 chunk

设计要点（面试要能讲）：
1. 先剔除 HTML 注释 —— 文档里 516 个废弃参数被 <!-- --> 包着，不剔除会污染检索
2. 配置项按 `##### 参数名` 切，一个参数一块，并拼成自解释文本
3. 错误码按表格行切，每块拼表头，否则模型不知道第二列是什么
4. 普通文档按 H1~H3 切，超长再按段落滑窗
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

# ---------------------------------------------------------------- 配置区

# 语料根目录（本地 StarRocks 仓库）
SRC = Path("<repo-root>/starrocks/docs/zh")

# 收录范围
DIRS = ["administration", "faq"]
EXTRA_FILES = ["sql-reference/Error_code.md"]

# 文档正文切分的参数（TODO(你)：试 400 / 600 / 800，比较召回率）
DOC_CHUNK_MAX = 600      # token
DOC_CHUNK_MIN = 60       # 小于这个值丢弃（多为导航、空节）
DOC_OVERLAP = 80         # 滑窗重叠

# 官网 base（只用于拼引用链接，可按实际站点调整）
SITE_BASE = "https://docs.starrocks.io/zh/docs/3.3"

# 输出
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "data" / "parsed" / "chunks.jsonl"

# ---------------------------------------------------------------- 正则

HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
MDX_IMPORT = re.compile(r"^\s*import\s+.+?from\s+.+?;?\s*$", re.M)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
FIELD = re.compile(r"^[-*]\s*([^：:]+)[：:]\s*(.*)$")
TABLE_ROW = re.compile(r"^\|([^|]*)\|([^|]*)\|\s*$")

# ---------------------------------------------------------------- 数据结构


@dataclass
class Chunk:
    id: str
    kind: str                  # config | error_code | doc
    text: str
    source: str                # 相对 SRC 的路径
    section: str               # 标题路径，如 "FE 配置项 > 日志 > log_roll_size_mb"
    url: str
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------- 工具

def read_md(path: Path) -> str:
    """读 markdown，去掉 MDX import 和 HTML 注释。"""
    raw = path.read_text(encoding="utf-8", errors="ignore")
    raw = MDX_IMPORT.sub("", raw)
    return HTML_COMMENT.sub("", raw)


def est_tokens(text: str) -> int:
    """粗估 token 数：中文按 1 字 1 token，其它按 4 字符 1 token。

    只用于切分阈值判断，不需要精确。
    """
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    other = len(text) - cjk
    return cjk + other // 4


STRUCT_CHARS = set("|-+ \t\n│─┌┐└┘├┤┬┴┼═║╔╗╚╝")


def is_low_value(text: str) -> bool:
    """过滤执行计划图、ASCII 表格碎片这类噪音。

    判据：几乎没有中文，且大半是制表符/空格。
    代码块不会被误杀（代码里字母多，结构字符比例低）。
    """
    s = text.strip()
    if not s:
        return True
    cjk = sum(1 for c in s if "\u4e00" <= c <= "\u9fff")
    if cjk >= 50:
        return False
    struct = sum(1 for c in s if c in STRUCT_CHARS)
    return struct / len(s) > 0.5 and cjk < 50


def make_url(rel: str) -> str:
    """相对路径 -> 官网链接。"""
    p = rel.replace("\\", "/")
    for ext in (".mdx", ".md"):
        if p.endswith(ext):
            p = p[: -len(ext)]
            break
    return f"{SITE_BASE}/{p}/"


def iter_files() -> list[Path]:
    files: list[Path] = []
    for d in DIRS:
        base = SRC / d
        files += sorted(base.rglob("*.md"))
        files += sorted(base.rglob("*.mdx"))
    files += [SRC / f for f in EXTRA_FILES]
    return [f for f in files if f.is_file()]


# ---------------------------------------------------------------- 解析：配置项

def parse_config(path: Path, side: str) -> list[Chunk]:
    """一个 `##### 参数名` = 一个 chunk。"""
    out: list[Chunk] = []
    rel = str(path.relative_to(SRC))
    lines = read_md(path).splitlines()

    h1 = h2 = h3 = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        m = HEADING.match(line)
        if not m:
            i += 1
            continue

        level, title = len(m.group(1)), m.group(2)

        if level == 1:
            h1 = title
        elif level == 2:
            h2 = title
        elif level == 3:
            h3 = title
        elif level == 5:
            # 收集这个参数块的所有行，直到下一个标题
            body: list[str] = []
            i += 1
            while i < len(lines) and not HEADING.match(lines[i]):
                body.append(lines[i])
                i += 1

            fields: dict[str, str] = {}
            for b in body:
                fm = FIELD.match(b.strip())
                if fm:
                    fields[fm.group(1).strip()] = fm.group(2).strip()

            # 没有字段的说明不是参数块，跳过
            if fields:
                name = title.strip()
                desc = fields.get("描述", "")
                text_lines = [
                    f"配置项：{name}",
                    f"所属模块：{h3 or h2}",
                    f"默认值：{fields.get('默认值', '（文档未给出）')}",
                ]
                if fields.get("类型"):
                    text_lines.append(f"类型：{fields['类型']}")
                if fields.get("单位"):
                    text_lines.append(f"单位：{fields['单位']}")
                if fields.get("是否动态"):
                    text_lines.append(f"是否动态：{fields['是否动态']}")
                if fields.get("引入版本"):
                    text_lines.append(f"引入版本：{fields['引入版本']}")
                if desc:
                    text_lines.append(f"描述：{desc}")

                out.append(
                    Chunk(
                        id=f"cfg:{side}:{name}",
                        kind="config",
                        text="\n".join(text_lines),
                        source=rel,
                        section=f"{h1} > {h3 or h2} > {name}",
                        url=make_url(rel),
                        meta={
                            "name": name,
                            "side": side.upper(),
                            "default": fields.get("默认值", ""),
                            "dynamic": fields.get("是否动态", ""),
                            "module": h3 or h2,
                        },
                    )
                )
            continue
        i += 1

    return out


# ---------------------------------------------------------------- 解析：错误码

def parse_error_codes(path: Path) -> list[Chunk]:
    """按错误码聚合。

    注意：原文里有 7 个码被复用于多种含义（如 5063 有 8 条），
    若按行切会互相覆盖、丢信息。所以这里按码聚合，一次给全。
    """
    rel = str(path.relative_to(SRC))
    grouped: dict[str, list[str]] = {}

    for line in read_md(path).splitlines():
        m = TABLE_ROW.match(line.strip())
        if not m:
            continue
        code, msg = m.group(1).strip(), m.group(2).strip()
        if not code.isdigit():
            continue
        grouped.setdefault(code, []).append(msg)

    out: list[Chunk] = []
    for code, msgs in grouped.items():
        if len(msgs) == 1:
            text = f"错误码：{code}\n错误信息：{msgs[0]}"
        else:
            body = "\n".join(f"{i}. {m}" for i, m in enumerate(msgs, 1))
            text = f"错误码：{code}\n错误信息（该码有多种含义，共 {len(msgs)} 条）：\n{body}"
        out.append(
            Chunk(
                id=f"err:{code}",
                kind="error_code",
                text=text,
                source=rel,
                section=f"错误码 > {code}",
                url=make_url(rel),
                meta={"code": code, "meanings": len(msgs)},
            )
        )
    return out


# ---------------------------------------------------------------- 解析：普通文档

def _windows(text: str, size: int, overlap: int) -> list[str]:
    """按段落贪心装箱；单段超长则硬切。"""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if not paras:
        return []

    chunks: list[str] = []
    buf: list[str] = []
    buf_tok = 0

    for p in paras:
        p_tok = est_tokens(p)
        if p_tok > size:  # 单段就超长，先冲掉缓冲，再硬切
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_tok = [], 0
            step = max(1, size - overlap)
            for s in range(0, len(p), step):
                chunks.append(p[s : s + size])
            continue
        if buf_tok + p_tok > size and buf:
            chunks.append("\n\n".join(buf))
            tail = buf[-1]
            buf = [tail] if est_tokens(tail) <= overlap else []
            buf_tok = est_tokens(tail) if buf else 0
        buf.append(p)
        buf_tok += p_tok

    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def parse_doc(path: Path) -> list[Chunk]:
    """按 H1~H3 聚合，超长再滑窗。"""
    rel = str(path.relative_to(SRC))
    lines = read_md(path).splitlines()

    sections: list[tuple[list[str], list[str]]] = []  # (标题栈, 正文行)
    heads: list[str] = []
    body: list[str] = []

    def flush() -> None:
        if body and "".join(body).strip():
            sections.append((heads.copy(), body.copy()))

    for line in lines:
        m = HEADING.match(line)
        if m:
            level, title = len(m.group(1)), m.group(2).strip()
            if level <= 3:
                flush()
                body.clear()
                if len(heads) >= level:
                    heads = heads[: level - 1]
                heads.append(title)
                continue
        body.append(line)

    flush()

    out: list[Chunk] = []
    n = 0
    for path_heads, blines in sections:
        text = "\n".join(blines).strip()
        if est_tokens(text) < DOC_CHUNK_MIN:
            continue
        prefix = " > ".join(path_heads) if path_heads else ""
        for piece in _windows(text, DOC_CHUNK_MAX, DOC_OVERLAP):
            if est_tokens(piece) < DOC_CHUNK_MIN:
                continue
            n += 1
            out.append(
                Chunk(
                    id=f"doc:{rel}#{n}",
                    kind="doc",
                    text=f"{prefix}\n\n{piece}" if prefix else piece,
                    source=rel,
                    section=prefix,
                    url=make_url(rel),
                    meta={"part": n},
                )
            )
    return out


# ---------------------------------------------------------------- 主流程

def main() -> None:
    files = iter_files()
    chunks: list[Chunk] = []

    for f in files:
        name = f.name
        if name == "FE_configuration.md":
            chunks += parse_config(f, "fe")
        elif name == "BE_configuration.md":
            chunks += parse_config(f, "be")
        elif name == "Error_code.md":
            chunks += parse_error_codes(f)
        else:
            chunks += parse_doc(f)

    # 去重 + 过滤空文本/低价值噪音
    seen: set[str] = set()
    uniq: list[Chunk] = []
    dropped = 0
    for c in chunks:
        if is_low_value(c.text):
            dropped += 1
            continue
        key = c.id if c.kind != "doc" else f"{c.source}|{c.text[:80]}"
        if key in seen:
            continue
        seen.add(key)
        uniq.append(c)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as fh:
        for c in uniq:
            fh.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")

    # 统计
    by_kind: dict[str, int] = {}
    for c in uniq:
        by_kind[c.kind] = by_kind.get(c.kind, 0) + 1

    tok = [est_tokens(c.text) for c in uniq]
    print(f"源文件      : {len(files)}")
    print(f"过滤噪声    : {dropped}")
    print(f"chunk 总数  : {len(uniq)}")
    for k, v in sorted(by_kind.items(), key=lambda x: -x[1]):
        print(f"  {k:<12}: {v}")
    if tok:
        print(f"token 估算  : 总 {sum(tok):,} / 平均 {sum(tok)//len(tok)} / 最大 {max(tok)}")
    print(f"输出        : {OUT}")


if __name__ == "__main__":
    main()

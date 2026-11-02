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


LOG_PATTERNS = [
    re.compile(r"^\s*at\s+[\w.$]+\(", re.M),          # Java 堆栈
    re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}", re.M),  # 日志时间戳
    re.compile(r"\b\w+(Exception|Error)\b"),           # 异常名
    re.compile(r"^\s*#\d+\s", re.M),                   # JVM 崩溃头
]


def is_log_dump(text: str) -> bool:
    """日志/堆栈转储：对检索没有价值，且会挤掉真正的内容。"""
    if sum(1 for p in LOG_PATTERNS if p.search(text)) >= 2:
        return True
    # 大段纯数据（JSON 报文、参数快照），几乎没有中文
    if est_tokens(text) > 900:
        cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
        if cjk < 30:
            return True
    return False


STRUCT_CHARS = set("|-+ \t\n│─┌┐└┘├┤┬┴┼═║╔╗╚╝")


def is_low_value(text: str) -> bool:
    """过滤执行计划图、ASCII 表格碎片这类噪音。

    判据：几乎没有中文，且大半是制表符/空格。
    代码块不会被误杀（代码里字母多，结构字符比例低）。
    """
    s = text.strip()
    if not s:
        return True
    lines = [ln for ln in s.split("\n") if ln.strip()]
    table_lines = sum(1 for ln in lines if _is_table_line(ln))
    if _has_table_sep(lines) or (lines and table_lines / len(lines) >= 0.6):
        return False                      # 是表格，保留（之前被误杀）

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
        if line.strip().startswith("```"):
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                i += 1
            i += 1
            continue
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

TABLE_SEP = re.compile(r"^\|?[\s:|-]*-[\s:|-]*\|\s*$")


def _has_table_sep(lines: list[str]) -> bool:
    """判据：块里存在 `|---|---|` 这种分隔行。

    比"以 | 开头"可靠：
      - 执行计划图/ASCII 图也大量用 |，但没有分隔行，不会被误判
      - 源文件里表格行常缺结尾的 |，靠首尾匹配会漏
    """
    return any(TABLE_SEP.match(ln.strip()) for ln in lines)


def _is_table_line(ln: str) -> bool:
    return ln.strip().startswith("|")


def _blocks(text: str) -> list[tuple[str, str]]:
    """切块：(内容, 类型)，类型为 code / table / text。

    为什么要把表格单独标出来：
        表格按行组织，按"空行分段"会当成一整段，超长后按字符硬切，
        切出来的碎片连表头都没有。单独标出来才能按行装箱、每块重复表头。
    """
    blocks: list[tuple[str, str]] = []
    buf: list[str] = []
    mode: str | None = None

    def flush() -> None:
        nonlocal buf, mode
        if buf:
            if mode == "pipe":
                kind = "table" if _has_table_sep(buf) else "text"
            else:
                kind = mode or "text"
            blocks.append(("\n".join(buf), kind))
            buf = []
        mode = None

    for ln in text.split("\n"):
        st = ln.strip()

        if st.startswith("```"):
            if mode == "code":
                buf.append(ln)
                flush()
            else:
                flush()
                mode = "code"
                buf = [ln]
            continue

        if mode == "code":
            buf.append(ln)
            continue

        if st.startswith("|"):
            if mode != "pipe":
                flush()
                mode = "pipe"
            buf.append(ln)
            continue

        if mode == "pipe":
            flush()

        if st == "":
            flush()
        else:
            buf.append(ln)

    flush()
    return blocks


def _split_code_block(blk: str, size: int) -> list[str]:
    """超长代码块按行切，每段补上围栏，保证每块都是完整代码。"""
    lines = blk.split("\n")
    fence = lines[0].strip()[:3] or "```"
    open_line = lines[0]
    body = lines[1:]
    if body and body[-1].strip().startswith("```"):
        body = body[:-1]

    parts: list[list[str]] = []
    cur: list[str] = []
    cur_tok = 0
    for ln in body:
        t = est_tokens(ln) + 1
        if cur_tok + t > size and cur:
            parts.append(cur)
            cur, cur_tok = [], 0
        cur.append(ln)
        cur_tok += t
    if cur:
        parts.append(cur)

    return [
        open_line + "\n" + "\n".join(part) + "\n" + fence
        for part in parts
    ]


def _split_table(blk: str, size: int) -> list[str]:
    """表格按行装箱，每块都重复表头，保证拿到的行能看懂。"""
    rows = [r for r in blk.split("\n") if r.strip()]
    if len(rows) <= 2:
        return [blk]

    sep = 1 if re.fullmatch(r"\|[\s:|-]+\|", rows[1].strip()) else 0
    header = rows[: sep + 1]
    body = rows[sep + 1 :]
    header_tok = est_tokens("\n".join(header))

    parts: list[list[str]] = []
    cur: list[str] = []
    cur_tok = header_tok
    for r in body:
        t = est_tokens(r) + 1
        if cur_tok + t > size and cur:
            parts.append(cur)
            cur, cur_tok = [], header_tok
        cur.append(r)
        cur_tok += t
    if cur:
        parts.append(cur)

    return ["\n".join(header + p) for p in parts]


def _windows(text: str, size: int, overlap: int) -> list[str]:
    """按块装箱：代码块整块放，段落块按大小装箱。"""
    chunks: list[str] = []
    buf: list[str] = []
    buf_tok = 0

    for blk, kind in _blocks(text):
        tok = est_tokens(blk)

        # 表格：按行装箱，每块重复表头
        if kind == "table":
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_tok = [], 0
            chunks.extend(_split_table(blk, size))
            continue

        is_code = kind == "code"

        # 代码块：优先整块保留；真的超长才按行切，且每段补围栏
        if is_code:
            if buf_tok + tok > size and buf:
                chunks.append("\n\n".join(buf))
                buf, buf_tok = [], 0
            if tok > size * 3 // 2:
                if buf:
                    chunks.append("\n\n".join(buf))
                    buf, buf_tok = [], 0
                chunks.extend(_split_code_block(blk, size))
            else:
                buf.append(blk)
                buf_tok += tok
            continue

        if tok > size:                  # 超长段落：先冲缓冲，再按字符硬切
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_tok = [], 0
            step = max(1, size - overlap)
            for i in range(0, len(blk), step):
                chunks.append(blk[i : i + size])
            continue

        if buf_tok + tok > size and buf:
            chunks.append("\n\n".join(buf))
            tail = buf[-1]
            buf = [tail] if est_tokens(tail) <= overlap else []
            buf_tok = est_tokens(tail) if buf else 0

        buf.append(blk)
        buf_tok += tok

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

    in_code = False
    for line in lines:
        # 代码块里的 `# 注释` 会被 HEADING 误判成标题，必须先挡住
        if line.strip().startswith("```"):
            in_code = not in_code
            body.append(line)
            continue

        m = None if in_code else HEADING.match(line)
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
        if is_low_value(c.text) or (c.kind == "doc" and is_log_dump(c.text)):
            dropped += 1
            continue
        key = c.id if c.kind != "doc" else f"{c.source}|{c.text[:80]}"
        if key in seen:
            continue
        # 防御：源文件本身可能有未闭合围栏（如 Deploy_faq.md），补齐后再入库
        if c.text.count("```") % 2 != 0:
            c.text = c.text.rstrip() + "\n```"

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

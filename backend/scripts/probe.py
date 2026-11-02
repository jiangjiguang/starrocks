"""探针脚本：验证语料能否按结构稳定切块（对应 01-design 待验证 #2）

不依赖任何第三方库，直接跑：
    cd backend && uv run python scripts/probe.py
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

SRC = Path("<repo-root>/starrocks/docs/zh")
DIRS = ["administration", "faq"]
EXTRA = ["sql-reference/Error_code.md"]

H5 = re.compile(r"^#####\s+(.+?)\s*$")
H_ANY = re.compile(r"^(#{1,5})\s+(.+?)\s*$")
FIELD = re.compile(r"^-\s*([^：:]+)[：:]\s*(.*)$")
ROW = re.compile(r"^\|([^|]+)\|([^|]+)\|\s*$")
# MDX 里被 <!-- --> 注释掉的段落（多为已废弃参数），必须剔除
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)


def read_markdown(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    return HTML_COMMENT.sub("", raw)


def iter_files() -> list[Path]:
    files: list[Path] = []
    for d in DIRS:
        files += sorted((SRC / d).rglob("*.md"))
        files += sorted((SRC / d).rglob("*.mdx"))
    files += [SRC / e for e in EXTRA]
    return [f for f in files if f.is_file()]


def parse_config_items(path: Path) -> list[dict]:
    """一个 `##### 参数名` = 一个 chunk。"""
    items: list[dict] = []
    category = ""
    lines = read_markdown(path).splitlines()

    i = 0
    while i < len(lines):
        line = lines[i]

        m = H_ANY.match(line)
        if m and len(m.group(1)) == 3:  # ### 分类
            category = m.group(2)
        elif m and len(m.group(1)) == 5:  # ##### 配置项
            name = m.group(2)
            body: list[str] = []
            i += 1
            while i < len(lines):
                if H_ANY.match(lines[i]) or lines[i].startswith("## "):
                    break
                body.append(lines[i])
                i += 1
            fields = {}
            for b in body:
                fm = FIELD.match(b.strip())
                if fm:
                    fields[fm.group(1).strip()] = fm.group(2).strip()
            if fields:  # 只有带字段的才算配置项
                items.append(
                    {
                        "kind": "config",
                        "name": name,
                        "category": category,
                        "default": fields.get("默认值", ""),
                        "dynamic": fields.get("是否动态", ""),
                        "desc": fields.get("描述", ""),
                        "source": str(path.relative_to(SRC)),
                    }
                )
            continue
        i += 1
    return items


def parse_error_codes(path: Path) -> list[dict]:
    """一行错误码 = 一个 chunk，前面拼表头。"""
    out: list[dict] = []
    for line in read_markdown(path).splitlines():
        m = ROW.match(line.strip())
        if not m:
            continue
        code, msg = m.group(1).strip(), m.group(2).strip()
        if not code.isdigit():
            continue
        out.append(
            {
                "kind": "error_code",
                "code": code,
                "message": msg,
                "text": f"|错误码|错误信息|\n| --- | --- |\n|{code}|{msg}|",
                "source": str(path.relative_to(SRC)),
            }
        )
    return out


def main() -> None:
    files = iter_files()
    configs: list[dict] = []
    errors: list[dict] = []
    others: list[Path] = []

    for f in files:
        if f.name == "Error_code.md":
            errors += parse_error_codes(f)
        elif "configuration" in f.name.lower():
            configs += parse_config_items(f)

    total_bytes = sum(f.stat().st_size for f in files)
    print(f"扫描文件      : {len(files)} 个")
    print(f"总体积        : {total_bytes / 1024:.0f} KB")
    print(f"配置项 chunk  : {len(configs)}")
    print(f"错误码 chunk  : {len(errors)}")

    if configs:
        by_file = Counter(c["source"] for c in configs)
        print("\n配置项来源分布：")
        for k, v in by_file.most_common():
            print(f"  {v:>4}  {k}")

        missing_default = [c for c in configs if not c["default"]]
        print(f"\n缺『默认值』的配置项: {len(missing_default)} 个"
              f"（{len(missing_default) / len(configs):.1%}）")

        print("\n抽样 3 条配置项：")
        for c in configs[:3]:
            print(json.dumps(c, ensure_ascii=False, indent=2))

    if errors:
        print("\n抽样 3 条错误码：")
        for e in errors[:3]:
            print(json.dumps(e, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

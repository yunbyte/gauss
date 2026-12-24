"""把清洗后的页面切成检索块，按文档类型选模式。

试卷与答案解析按题号切：行首题号（17. / 17．）开启新块，一道题一块，
这是取证实验里同题检索全中的前提；讲义资料按标题与段落聚合。块带
类型、题号范围、标题与页码，供核对界面修改与检索结果定位。
"""

from __future__ import annotations

import re

# 讲义段落块的字数上限
MAX_CHUNK_LEN = 600

# 行首题号：一或两位数字加点（全角半角均可），后面不紧跟数字（排除小数、
# 版本号）；OCR 把题号输出成标题行时，剥掉 # 记号后同样是这个形态
QUESTION_HEAD = re.compile(r"^(\d{1,2})[.．](?!\d)")
# 大题标题：一、二、……开头的行
SECTION_HEAD = re.compile(r"^[一二三四五六七八九十]+、")
# 标题行记号（清洗层保留 # 给讲义切块用，试卷切块在匹配时剥掉）
_HEADING_MARK = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+")


def _question_line(line: str) -> str:
    """去掉行首标题记号后的行文本，供题号与大题标题匹配。"""
    stripped = line.strip()
    return _HEADING_MARK.sub("", stripped) if stripped.startswith("#") else stripped


def _new_chunk(kind: str, text: str, number: int | None, title: str,
               pages: set[int | None]) -> dict:
    real = sorted(p for p in pages if p is not None)
    return {
        "kind": kind,
        "q_from": number,
        "q_to": number,
        "title": title,
        "page_from": real[0] if real else None,
        "page_to": real[-1] if real else None,
        "text": text,
    }


def _page_lines(pages: list[tuple[int | None, str]]) -> list[tuple[int | None, str]]:
    return [(page, line) for page, text in pages for line in text.splitlines()]


def split_by_question(pages: list[tuple[int | None, str]], kind: str) -> list[dict]:
    """按题号把试卷/答案解析切成一道题一块。

    大题标题（一、选择题）切换当前标题，作为其后每块的首行保留；标题与
    首题之间的说明行丢弃，但其中若含「（表格未识别）」（如选择题答案
    表）则保留为无题号块，由核对时人工补题号。卷头（标题、考生须知等）
    在第一个大题标题或题号之前，同样只保留表格占位。同一题号被分页隔开
    时合并相邻块；非相邻的重复题号保留为独立块，交给可疑标记提示。
    """
    lines = _page_lines(pages)
    # 正文起点：第一个大题标题，没有则取第一个行首题号；都没有则整篇丢弃
    body_start = len(lines)
    for index, (_, line) in enumerate(lines):
        if SECTION_HEAD.match(_question_line(line)):
            body_start = index
            break
    else:
        for index, (_, line) in enumerate(lines):
            if QUESTION_HEAD.match(_question_line(line)):
                body_start = index
                break
    if body_start >= len(lines):
        return []

    # 卷头里的表格占位（答题卡说明等）保留为无题号块
    chunks: list[dict] = []
    preamble = "\n".join(_question_line(line) for _, line in lines[:body_start])
    if "（表格未识别）" in preamble:
        chunks.append(
            _new_chunk(kind, preamble.strip(), None, "",
                       {p for p, _ in lines[:body_start]})
        )

    # 逐行分组成块。group 里的 number 为 None 表示某大题下、首题之前的
    # 内容（大题说明），默认丢弃，含表格占位时保留
    groups: list[dict] = []
    current: dict | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            groups.append(current)
        current = None

    for page, line in lines[body_start:]:
        stripped = _question_line(line)
        if not stripped:
            if current is not None:
                current["lines"].append((page, ""))
            continue
        if SECTION_HEAD.match(stripped):
            flush()
            current = {"number": None, "section": stripped, "lines": []}
            continue
        question = QUESTION_HEAD.match(stripped)
        if question:
            flush()
            current = {
                "number": int(question.group(1)),
                "section": groups[-1]["section"] if groups else "",
                "lines": [(page, stripped)],
            }
            continue
        if current is None:
            current = {"number": None, "section": groups[-1]["section"] if groups else "",
                       "lines": []}
        current["lines"].append((page, stripped))
    flush()

    # 无题号的组：含表格占位的保留，纯说明文字丢弃
    kept: list[dict] = []
    for group in groups:
        if group["number"] is None:
            text = _group_text(group)
            if "（表格未识别）" in text:
                kept.append({"number": None, "section": group["section"], "lines": group["lines"]})
            continue
        if kept and kept[-1]["number"] == group["number"]:
            # 分页隔开的同题号：并入上一块
            kept[-1]["lines"].extend(group["lines"])
        else:
            kept.append(group)

    for group in kept:
        text = _group_text(group)
        pages_in = {p for p, _ in group["lines"]}
        chunks.append(_new_chunk(kind, text, group["number"], group["section"], pages_in))
    return chunks


def _group_text(group: dict) -> str:
    """块的正文：只有内容行。

    大题标题存进块的 title 字段供展示与定位，不进正文——实测标题
    混进正文会把题目向量带偏（同题相似度 0.78 → 0.48）。
    """
    return "\n".join(line for _, line in group["lines"]).strip()


def split_sections(pages: list[tuple[int | None, str]],
                   max_len: int = MAX_CHUNK_LEN) -> list[dict]:
    """讲义模式：按标题行与段落聚合切块，保持标题上下文与公式完整。"""
    chunks: list[dict] = []
    heading = ""
    current = ""
    current_pages: set[int | None] = set()
    formula_open = False

    def flush() -> None:
        nonlocal current, current_pages
        text = current.strip()
        if text:
            chunks.append(_new_chunk("section", text, None, heading, set(current_pages)))
        current = ""
        current_pages = set()

    def start(paragraph: str, page: int | None) -> None:
        nonlocal current, current_pages
        prefix = f"{heading}\n" if heading else ""
        current = (prefix + paragraph).strip()
        current_pages = {page}

    for page, raw in _page_lines(pages):
        line = raw.rstrip()
        if formula_open:
            current += "\n" + line
            current_pages.add(page)
            if line.count("$$") % 2 == 1:
                formula_open = False
                flush()
            continue
        if line.startswith("#"):
            flush()
            heading = line
            current = line
            current_pages = {page}
            continue
        if not line.strip():
            continue
        if line.count("$$") % 2 == 1:
            formula_open = True
        # 单行超过上限时先硬切，保证入库块不超过块长
        pieces = []
        while len(line) > max_len:
            pieces.append(line[:max_len])
            line = line[max_len:]
        pieces.append(line)
        for piece in pieces:
            if current:
                if len(current) + len(piece) + 1 > max_len:
                    flush()
                    start(piece, page)
                else:
                    current += "\n" + piece
                    current_pages.add(page)
            else:
                start(piece, page)
        if len(current) > max_len:
            flush()
    flush()
    return chunks


def split_question_texts(text: str) -> list[str]:
    """把多题的识别文本按行首题号拆成单题文本，作为检索查询。

    拆不出题号（单题或追问）时返回原文整体。
    """
    lines = text.splitlines()
    bodies: list[tuple[int, list[str]]] = []
    current_number: int | None = None
    current: list[str] = []
    for line in lines:
        match = QUESTION_HEAD.match(_question_line(line))
        if match:
            if current_number is not None:
                bodies.append((current_number, current))
            current_number = int(match.group(1))
            current = [line]
        elif current_number is not None:
            current.append(line)
    if current_number is not None:
        bodies.append((current_number, current))
    if not bodies:
        return [text]
    return ["\n".join(body).strip() for _, body in bodies if "\n".join(body).strip()]

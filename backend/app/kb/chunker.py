"""把解析出的 Markdown 切成检索块。

按标题行与段落聚合：标题行开启新块并作为块首行，为块内内容
提供上下文；段落逐段并入，块长超过上限就封块，新块用所属标题
作前缀延续上下文。公式块（$$...$$）视为一个段落整体处理，
不在中途切断。
"""

from __future__ import annotations

MAX_CHUNK_LEN = 600


def split_chunks(markdown: str, max_len: int = MAX_CHUNK_LEN) -> list[str]:
    """把 Markdown 切成若干检索块，保持标题上下文与公式完整。"""
    chunks: list[str] = []
    heading = ""
    current = ""
    formula_open = False

    def flush() -> None:
        nonlocal current
        text = current.strip()
        if text:
            chunks.append(text)
        current = ""

    def start(paragraph: str) -> None:
        nonlocal current
        prefix = f"{heading}\n" if heading else ""
        current = (prefix + paragraph).strip()

    for raw in markdown.splitlines():
        line = raw.rstrip()
        if formula_open:
            current += "\n" + line
            if line.count("$$") % 2 == 1:
                formula_open = False
                flush()
            continue
        if line.startswith("#"):
            flush()
            heading = line
            current = line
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
                    start(piece)
                else:
                    current += "\n" + piece
            else:
                start(piece)
        if len(current) > max_len:
            flush()
    flush()
    return chunks

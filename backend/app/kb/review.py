"""核对辅助：为草稿块计算可疑标记，提示人工检查的位置。

标记只做提示不做拦截：全部由服务端纯函数计算，可单测；含可疑块的
文档仍允许确认入库，是否处理由人工判断。
"""

from __future__ import annotations

import re

# 与 clean.py 的替换文案一致
TABLE_MARK = "（表格未识别）"

_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*)?/?>")
_QUESTION_HEAD = re.compile(r"^(\d{1,2})[.．](?!\d)")

# 单块长度红线：超过视为可能粘连了下一题，低于视为识别残缺
MAX_CHUNK_CHARS = 1200
MIN_CHUNK_CHARS = 15


def chunk_marks(chunk: dict) -> list[str]:
    """单块内的可疑点，返回给人看的原因短语列表。"""
    text = chunk.get("text", "")
    marks: list[str] = []
    if TABLE_MARK in text:
        marks.append("表格未识别，需对照原图补录")
    if "<!--" in text or _TAG.search(text) or "\ufffd" in text:
        marks.append("残留 HTML 标记或乱码")
    if len(text) > MAX_CHUNK_CHARS:
        marks.append(f"块过长（{len(text)} 字），可能粘了下一题")
    if len(text.strip()) < MIN_CHUNK_CHARS:
        marks.append("块过短，识别可能残缺")
    if chunk.get("kind") in ("question", "answer"):
        # 块内除自身题号行之外再无行首题号；出现了就是粘连
        heads = [
            line for line in text.splitlines()
            if line.strip() and _QUESTION_HEAD.match(line.strip())
        ]
        if len(heads) > 1:
            marks.append("块内出现第二个题号，疑似多题粘连")
        if chunk.get("q_from") is None:
            marks.append("缺题号，请对照原图补题号或删除")
    return marks


def doc_marks(chunks: list[dict]) -> dict[int, list[str]]:
    """跨块检查题号序列：重号、乱序、断档，返回 {块下标: 标记}。

    下标对应传入列表的顺序，即落库后的块序号减一。
    """
    numbered = [
        (index, chunk["q_from"], chunk["q_to"])
        for index, chunk in enumerate(chunks)
        if chunk.get("kind") in ("question", "answer") and chunk.get("q_from") is not None
    ]
    marks: dict[int, list[str]] = {}
    seen: dict[int, list[int]] = {}
    for index, low, high in numbered:
        for number in range(low, high + 1):
            seen.setdefault(number, []).append(index)
    for number, indexes in seen.items():
        if len(indexes) > 1:
            for index in indexes:
                marks.setdefault(index, []).append(f"题号 {number} 在多个块中重复出现")
    for (_, low_a, high_a), (index_b, low_b, _) in zip(numbered, numbered[1:]):
        if low_b < low_a:
            marks.setdefault(index_b, []).append("题号顺序颠倒")
        elif low_b > high_a + 1:
            missing = f"{high_a + 1}" if high_a + 1 == low_b - 1 else f"{high_a + 1}~{low_b - 1}"
            marks.setdefault(index_b, []).append(f"题号 {missing} 缺失，可能识别漏题")
    return marks


def review_chunks(chunks: list[dict]) -> list[dict]:
    """给每块附上 suspicious 标记列表，返回新的块列表。"""
    numbered_marks = doc_marks(chunks)
    result = []
    for index, chunk in enumerate(chunks):
        item = dict(chunk)
        item["suspicious"] = chunk_marks(chunk) + numbered_marks.get(index, [])
        result.append(item)
    return result

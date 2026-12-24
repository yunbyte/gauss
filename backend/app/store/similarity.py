"""题库复用的键推导与词面相似度。

精确层用规范化题目文本、图片哈希与模型名做键，各模型的解答各存各的；
相似层用字符二元组余弦——
中学题目文本短、符号多，词面特征已经够分「同题/近题/新题」，
不引入向量模型，接口留好后续可换语义向量。
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter


def normalize_question(text: str) -> str:
    """题目文本归一：压掉空白与常见排版差异，保数字与符号原样。"""
    return re.sub(r"\s+", "", text)


def question_key(text: str, image_hash: str, model: str) -> str:
    """精确层缓存键：归一文本、可选图片哈希与模型名联合 sha256。

    模型名进键之后，换模型提问不会重放另一个模型生成的解答。
    """
    payload = normalize_question(text) + "|" + image_hash + "|" + model
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _bigrams(text: str) -> Counter:
    normalized = normalize_question(text)
    if len(normalized) < 2:
        return Counter(normalized)
    return Counter(normalized[i : i + 2] for i in range(len(normalized) - 1))


def similarity(left: str, right: str) -> float:
    """字符二元组余弦相似度，范围 0 到 1。"""
    if not left.strip() or not right.strip():
        return 0.0
    a, b = _bigrams(left), _bigrams(right)
    if not a or not b:
        return 0.0
    common = set(a) & set(b)
    dot = sum(a[k] * b[k] for k in common)
    norm = (sum(v * v for v in a.values()) ** 0.5) * (sum(v * v for v in b.values()) ** 0.5)
    return dot / norm if norm else 0.0


def containment(query: str, text: str) -> float:
    """查询词面在文本中的包含度，范围 0 到 1。

    知识块通常远长于题目，余弦相似度会被块长稀释；这里改算查询
    侧二元组有多少落在块里，衡量「题目的词面有多少命中了块」，
    适合短查询对长文本的检索场景。
    """
    if not query.strip() or not text.strip():
        return 0.0
    a, b = _bigrams(query), _bigrams(text)
    if not a:
        return 0.0
    hit = sum(min(n, b.get(k, 0)) for k, n in a.items())
    return hit / sum(a.values())

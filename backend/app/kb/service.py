"""知识库服务：后台解析入库、分块落库与解题期检索。"""

from __future__ import annotations

from app.store import db

# 检索返回条数与包含度阈值；块远长于题目，阈值按包含度校准
KB_TOP_K = 2
KB_SIM_MIN = 0.3


async def ingest(doc_id: str, filename: str, data: bytes) -> None:
    """后台解析入库：解析 → 切块 → 写块 → 就绪；失败原因落库。"""
    from app.kb.chunker import split_chunks
    from app.kb.parse import parse_document

    db.update_kb_document(doc_id, status="parsing")
    try:
        markdown = await parse_document(filename, data)
        if not markdown.strip():
            raise ValueError("未解析出任何文本内容")
        chunks = [c for c in split_chunks(markdown) if len(c) >= 10]
        if not chunks:
            raise ValueError("切分后没有有效内容块")
        db.replace_kb_chunks(doc_id, chunks)
        db.update_kb_document(doc_id, status="ready", error="", markdown=markdown)
    except Exception as exc:  # noqa: BLE001 失败原因落库供前端展示
        db.update_kb_document(doc_id, status="failed", error=str(exc))


def retrieve(query: str) -> list[dict]:
    """按查询词面包含度检索知识块，返回得分达标的 top_k 条。"""
    if not query.strip():
        return []
    return db.find_kb_chunks(query.strip(), KB_TOP_K, KB_SIM_MIN)

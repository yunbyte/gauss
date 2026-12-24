"""知识库服务：入库流程、核对数据组装与解题期检索。

入库流程：解析 → 清洗 → 按文档类型切块 → 草稿块落库（review）→
人工核对 → 确认时算向量（ready）。只有 ready 的文档参与检索。
"""

from __future__ import annotations

from app.store import db

# 检索返回条数
KB_TOP_K = 3
# 入围阈值：向量相似度与词面包含度分别过闸（并集）。初值来自取证
# 实验（同题向量最低 0.78、讲义命中约 0.70、库外最高 0.68），在评测
# 集上校准后在 service 集中调整
VEC_MIN = 0.60
CONT_MIN = 0.30
# 综合分达到该值视作同题或近题，配对答案文档时据此带出解析
SAME_QUESTION_SCORE = 0.72

# 文档类型：试卷 / 答案解析 / 讲义资料
KIND_PAPER = "paper"
KIND_ANSWER = "answer"
KIND_NOTES = "notes"
_KIND_LABELS = {KIND_PAPER: "试卷", KIND_ANSWER: "答案解析", KIND_NOTES: "讲义资料"}

# 文档状态流转：pending 登记后、parsing 识别中、review 待核对、
# indexing 建索引中、ready 已入库、failed 失败
_STATUS_LABELS = {
    "pending": "已登记",
    "parsing": "识别中",
    "review": "待核对",
    "indexing": "建索引中",
    "ready": "已入库",
    "failed": "失败",
}


def doc_kind_label(doc_kind: str) -> str:
    return _KIND_LABELS.get(doc_kind, doc_kind)


def status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


def guess_doc_kind(filename: str) -> str:
    """按文件名猜文档类型：含答案/解析为答案解析，含试卷/真题等为试卷。

    猜错没关系，核对界面里可以改，改完按新类型重新切分。
    """
    name = filename or ""
    if any(word in name for word in ("答案", "解析", "评分")):
        return KIND_ANSWER
    if any(word in name for word in ("试卷", "中考", "高考", "真题", "模拟", "练习")):
        return KIND_PAPER
    return KIND_NOTES


async def ingest(doc_id: str, filename: str, data: bytes,
                 page_range: tuple[int, int] | None = None) -> None:
    """后台解析入库：解析 → 清洗切块 → 草稿块落库 → 待核对。

    失败原因落库供前端展示；此处刻意不进 ready，等人工确认。
    """
    from app.kb.chunker import split_by_question, split_sections
    from app.kb.clean import clean_pages
    from app.kb.parse import parse_document

    doc = db.get_kb_document(doc_id)
    doc_kind = (doc or {}).get("doc_kind") or guess_doc_kind(filename)
    db.update_kb_document(doc_id, status="parsing", doc_kind=doc_kind)
    try:
        markdown, total_pages = await parse_document(filename, data, page_range)
        if not markdown.strip():
            raise ValueError("未解析出任何文本内容")
        db.update_kb_document(doc_id, markdown=markdown, pages=total_pages)
        chunks = _split(doc_kind, clean_pages(markdown))
        if not chunks:
            raise ValueError("切分后没有有效内容块")
        db.replace_kb_chunks(doc_id, chunks)
        db.update_kb_document(doc_id, status="review")
    except Exception as exc:  # noqa: BLE001 失败原因落库供前端展示
        db.update_kb_document(doc_id, status="failed", error=str(exc))


def _split(doc_kind: str, pages: list) -> list[dict]:
    """按文档类型切块：试卷与答案解析按题号，讲义按标题段落。

    块的 kind 是检索语义（question/answer/section），与文档类型
    （paper/answer/notes）是两回事：试卷的块是 question。
    """
    from app.kb.chunker import split_by_question, split_sections

    if doc_kind in (KIND_PAPER, KIND_ANSWER):
        chunk_kind = "question" if doc_kind == KIND_PAPER else "answer"
        return split_by_question(pages, chunk_kind)
    return split_sections(pages)


def resplit(doc_id: str, doc_kind: str) -> dict | None:
    """核对中改文档类型后重新切分：用已存的识别文本，不重新识别。"""
    from app.kb.clean import clean_pages

    doc = db.get_kb_document(doc_id)
    if not doc:
        return None
    db.update_kb_document(doc_id, doc_kind=doc_kind)
    chunks = _split(doc_kind, clean_pages(doc.get("markdown", "")))
    db.replace_kb_chunks(doc_id, chunks)
    return build_review(doc_id)


def build_review(doc_id: str) -> dict | None:
    """核对页数据：文档信息 + 全部草稿块 + 可疑标记。"""
    from app.kb.review import review_chunks

    doc = db.get_kb_document(doc_id)
    if not doc:
        return None
    doc.pop("markdown", None)
    doc["chunks"] = review_chunks(db.get_kb_chunks(doc_id))
    doc["suspicious_count"] = sum(1 for c in doc["chunks"] if c["suspicious"])
    return doc


async def confirm(doc_id: str) -> dict:
    """确认入库：计算各块向量后转 ready。

    嵌入模型不可用时同样转 ready，检索自动退回只用词面包含度，
    返回里带 warning 说明。
    """
    from app.kb import embedder

    db.update_kb_document(doc_id, status="indexing")
    warning = ""
    chunks = db.get_kb_chunks(doc_id)
    try:
        vectors = await embedder.embed_texts([c["text"] for c in chunks])
    except Exception as exc:  # noqa: BLE001 向量失败不拦入库
        vectors = None
        warning = f"向量计算失败：{exc}"
    if vectors:
        db.set_chunk_embeddings(doc_id, {c["seq"]: v for c, v in zip(chunks, vectors)})
    elif embedder.unavailable_reason():
        warning = warning or embedder.unavailable_reason()
    db.update_kb_document(doc_id, status="ready")
    doc = db.get_kb_document(doc_id)
    doc.pop("markdown", None)
    doc["warning"] = warning
    return doc


def _query_texts(question: str, ocr_markdown: str | None) -> list[str]:
    """检索查询文本：图片题按题号拆开逐题检索，文字题用题目整体。

    查询侧同样过一遍清洗，保证与入库块的词面口径一致。
    """
    from app.kb.chunker import split_question_texts
    from app.kb.clean import clean_text

    if ocr_markdown:
        cleaned = clean_text(ocr_markdown)
        texts = split_question_texts(cleaned)
        return [t for t in texts if t.strip()] or ([cleaned] if cleaned.strip() else [])
    if question.strip():
        return [clean_text(question).strip()]
    return []


async def retrieve(question: str, ocr_markdown: str | None = None) -> list[dict]:
    """混合检索知识块：向量与词面并集入围，综合分排序取前 KB_TOP_K 条。

    图片题的识别文本含多道题时按题拆开逐题检索：每题自己的第 1 名
    先入选（保证页面上的每道题都有对应资料），其余按综合分补位；
    入选上限随题数放宽（至多 6 条），避免整页题集把参考资料挤占。
    """
    from app.kb import embedder

    queries = _query_texts(question, ocr_markdown)
    if not queries:
        return []
    vectors = await embedder.embed_texts(queries)
    if len(queries) == 1 or vectors is None:
        return db.search_kb_chunks(queries, vectors, VEC_MIN, CONT_MIN, KB_TOP_K)

    per_query: list[list[dict]] = []
    pool: dict[tuple[str, int], dict] = {}
    for query, vector in zip(queries, vectors):
        hits = db.search_kb_chunks([query], [vector], VEC_MIN, CONT_MIN, KB_TOP_K)
        per_query.append(hits)
        for item in hits:
            key = (item["doc_id"], item["seq"])
            if key not in pool or item["score"] > pool[key]["score"]:
                pool[key] = item
    cap = max(KB_TOP_K, min(len(queries) + 1, 6))
    chosen: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for hits in per_query:
        if not hits:
            continue
        first = hits[0]
        key = (first["doc_id"], first["seq"])
        if key not in seen:
            chosen.append(first)
            seen.add(key)
    for key, item in sorted(pool.items(), key=lambda pair: -pair[1]["score"]):
        if len(chosen) >= cap:
            break
        if key not in seen:
            chosen.append(item)
            seen.add(key)
    chosen.sort(key=lambda item: -item["score"])
    return chosen


def _locator(item: dict) -> str:
    """块的定位描述：题号范围或标题，展示给用户看。"""
    if item.get("q_from") is not None:
        low, high = item["q_from"], item.get("q_to") or item["q_from"]
        return f"第 {low} 题" if low == high else f"第 {low}-{high} 题"
    return item.get("title") or ""


async def retrieve_with_analysis(question: str, ocr_markdown: str | None = None):
    """检索并尝试带出同题解析（第二批的配对功能）。

    返回 (hits, analysis)。命中试卷里的题且综合分达标、该试卷已配对
    答案文档、答案里找得到覆盖该题号的块时，analysis 为第一条参考
    资料（文档名/定位/文本），否则为 None。
    """
    hits = await retrieve(question, ocr_markdown)
    for item in hits:
        # 题目块只出现在试卷文档里；命中且分数达标即视作同题或近题
        if item.get("kind") != "question" or item["score"] < SAME_QUESTION_SCORE:
            continue
        if item.get("q_from") is None:
            continue
        paper_doc = db.get_kb_document(item["doc_id"])
        answer_id = (paper_doc or {}).get("answer_doc_id")
        if not answer_id:
            continue
        blocks = db.find_kb_answer_chunks(answer_id, item["q_from"])
        if not blocks:
            continue
        answer_doc = db.get_kb_document(answer_id) or {}
        analysis = {
            "document": answer_doc.get("filename", ""),
            "locator": _locator({"q_from": item["q_from"], "q_to": item["q_from"]}),
            "kind": KIND_ANSWER,
            "same_question": True,
            "text": "\n\n".join(b["text"] for b in blocks)[:1500],
        }
        return hits, analysis
    return hits, None

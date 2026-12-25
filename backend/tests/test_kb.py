"""知识库测试：清洗、按题号切块、可疑标记、解析分派、核对流程、
混合检索、配对带出、接口流转与解题注入。"""

import asyncio
import hashlib
import io
import subprocess
import sys
import textwrap

import numpy as np
from fastapi.testclient import TestClient

from app.agent.solver import solve_stream
from app.kb import embedder, service
from app.kb.chunker import split_by_question, split_question_texts, split_sections
from app.kb.clean import clean_pages, clean_text
from app.kb.parse import file_type_of, parse_document
from app.kb.review import chunk_marks, doc_marks, review_chunks
from app.main import app
from app.store import db

client = TestClient(app)

DOC_MD = (
    "# 勾股定理\n\n"
    "直角三角形两直角边 a、b 的平方和等于斜边 c 的平方，即 a² + b² = c²。"
    "斜边是直角三角形中最长的边。\n\n"
    "## 常见勾股数\n\n"
    "3、4、5 与 5、12、13 是最常见的两组勾股数，解题时可直接代入检验。"
)
QUERY = "直角三角形两直角边为 3 和 4，求斜边长。"


async def collect(stream):
    return [ev async for ev in stream]


def cleanup_doc(doc_id: str) -> None:
    client.delete(f"/api/kb/documents/{doc_id}")


# ---------- 清洗 ----------

def test_clean_keeps_inequality_removes_tags():
    text = '<div style="text-align: center;">一、选择题</div>\n解不等式 -2<x<3 与 a<b\\leq 3。'
    cleaned = clean_text(text)
    assert "一、选择题" in cleaned and "<div" not in cleaned and "</div>" not in cleaned
    assert "-2<x<3" in cleaned and "a<b\\leq 3" in cleaned


def test_clean_table_and_image_placeholders():
    table = '<img src="imgs/img_in_table_box_165_464_1744_654.jpg" alt="Image" width="82%" />'
    image = '<img src="imgs/img_in_image_box_289_2034_1604_226.jpg" alt="Image" width="8%" />'
    cleaned = clean_text(f"表格：{table} 图：{image}")
    assert "（表格未识别）" in cleaned and "（图）" in cleaned and "<img" not in cleaned


def test_clean_pages_splits_and_keeps_headings():
    md = "# 卷名\n\n引言\n\n<!-- 第 1 页 -->\n\n# 第一部分\n\n正文一\n\n<!-- 第 3 页 -->\n\n正文二"
    pages = clean_pages(md)
    assert [p for p, _ in pages] == [None, 1, 3]
    assert "卷名" in pages[0][1]
    # 标题记号保留给讲义切块用；试卷切块由 chunker 匹配题号时剥掉
    assert "第一部分" in pages[1][1] and "# 第一部分" in pages[1][1]
    assert "正文二" in pages[2][1]


# ---------- 按题号切块 ----------

def _paper_pages(lines_per_page):
    """把 {页码: 行列表} 组成 clean_pages 的输出形态。"""
    return [(page, "\n".join(lines)) for page, lines in lines_per_page.items()]


def test_split_by_question_basic():
    pages = _paper_pages(
        {
            1: [
                "数学试卷",
                "一、选择题（本题共16分，每小题2分）",
                "1.计算 4sin45° 的值为",
                "2.下列运算正确的是",
                "（1）子步骤不算新题",
                "2.5 是小数不触发切分",
                "二、填空题（本题共16分）",
                "3.填空题内容",
            ]
        }
    )
    chunks = split_by_question(pages, "question")
    numbers = [c["q_from"] for c in chunks if c["q_from"] is not None]
    assert numbers == [1, 2, 3]
    q1 = chunks[0]
    # 大题标题只进 title 不进正文：标题混进正文会把题目向量带偏
    assert q1["text"].startswith("1.计算")
    assert q1["title"] == "一、选择题（本题共16分，每小题2分）"
    assert q1["page_from"] == 1 and q1["page_to"] == 1
    # 大题说明行（无题号、无占位）被丢弃
    assert all("子步骤" not in c["text"] or c["q_from"] == 2 for c in chunks)
    assert not any("2.5 是小数" in c["text"].splitlines()[0] and c["q_from"] != 2 for c in chunks)


def test_split_by_question_merges_across_pages():
    pages = _paper_pages(
        {
            1: ["一、解答题", "17.第一问：求证 AB 平行于 CD。", "（1）先连接 BD；"],
            2: ["（2）再证三角形全等，得证。", "18.下一题内容"],
        }
    )
    chunks = split_by_question(pages, "question")
    q17 = next(c for c in chunks if c["q_from"] == 17)
    assert "第一问" in q17["text"] and "三角形全等" in q17["text"]
    assert q17["page_from"] == 1 and q17["page_to"] == 2


def test_split_by_question_keeps_placeholder_chunks():
    pages = _paper_pages(
        {
            1: [
                "答案卷",
                "一、选择题",
                '<img src="imgs/img_in_table_box_1_2_3_4.jpg" alt="Image" />',
                "二、解答题",
                "17.解答题一",
            ]
        }
    )
    pages = [(p, clean_text(t)) for p, t in pages]
    chunks = split_by_question(pages, "answer")
    unnumbered = [c for c in chunks if c["q_from"] is None]
    assert len(unnumbered) == 1
    assert "（表格未识别）" in unnumbered[0]["text"]
    assert unnumbered[0]["title"] == "一、选择题"
    assert next(c for c in chunks if c["q_from"] == 17)


def test_split_sections_keeps_heading_and_formula():
    pages = [(None, "## 勾股定理\n\n公式：$$a^2 + b^2 = c^2$$\n\n斜边是最长边。\n\n" + "长段落内容。" * 150)]
    chunks = split_sections(pages)
    assert any("勾股定理" in c["text"] for c in chunks)
    assert any("$$a^2 + b^2 = c^2$$" in c["text"] for c in chunks)
    assert all(len(c["text"]) <= 620 for c in chunks)
    assert all(c["kind"] == "section" for c in chunks)


def test_split_question_texts():
    text = "1.计算 3+4\n\n2.解方程 x+1=2\n解答：x=1"
    parts = split_question_texts(text)
    assert len(parts) == 2 and parts[0].startswith("1.") and "x=1" in parts[1]
    assert split_question_texts("求斜边长。") == ["求斜边长。"]


# ---------- 可疑标记 ----------

def test_chunk_marks():
    assert any("表格" in m for m in chunk_marks({"kind": "question", "q_from": 1, "text": "题干（表格未识别）"}))
    assert any("缺题号" in m for m in chunk_marks({"kind": "question", "q_from": None, "text": "题干内容足够长用来通过最短检查"}))
    assert any("过长" in m for m in chunk_marks({"kind": "question", "q_from": 1, "q_to": 1, "text": "字" * 1300}))
    assert any("过短" in m for m in chunk_marks({"kind": "question", "q_from": 1, "q_to": 1, "text": "太短"}))
    sticky = {"kind": "question", "q_from": 1, "q_to": 1, "text": "1.第一题题干内容\n2.第二题题干内容"}
    assert any("第二个题号" in m for m in chunk_marks(sticky))
    assert any("残留" in m for m in chunk_marks({"kind": "section", "text": "正文 <div> 残留"}))
    assert chunk_marks({"kind": "section", "text": "讲义正常段落内容，这一段的长度肯定超过最短限制。"}) == []


def test_doc_marks_gap_and_duplicate():
    chunks = [
        {"kind": "question", "q_from": 1, "q_to": 2, "text": "题一"},
        {"kind": "question", "q_from": 5, "q_to": 5, "text": "题五"},
        {"kind": "question", "q_from": 4, "q_to": 4, "text": "题四甲"},
        {"kind": "question", "q_from": 4, "q_to": 4, "text": "题四乙"},
    ]
    marks = doc_marks(chunks)
    assert any("缺失" in m for m in marks[1])
    assert any("重复" in m for m in marks[2]) and any("重复" in m for m in marks[3])
    assert any("颠倒" in m for m in marks[2])


def test_review_chunks_flags():
    flagged = review_chunks([{"kind": "question", "q_from": None, "text": "短"}])
    assert flagged[0]["suspicious"]


# ---------- 解析与文档类型 ----------

def test_parse_dispatch():
    assert file_type_of("讲义.md") == "text"
    assert file_type_of("试卷.pdf") == "pdf"
    md, pages = asyncio.run(parse_document("notes.md", "斜边与勾股定理".encode("utf-8")))
    assert "勾股" in md and pages == 0


def _image_pdf(page_count: int, label: str = "pythagoras") -> bytes:
    """label 进页面文字，保证不同用例渲染出的页图字节不同。

    识别缓存按页图字节的哈希取键；默认字体画不出中文，标签必须用
    ASCII，否则两份测试 PDF 的页图字节相同，上一个用例的假识别结果
    会经缓存串进下一个用例。
    """
    from PIL import Image, ImageDraw

    pages = []
    for index in range(page_count):
        image = Image.new("RGB", (600, 400), "white")
        ImageDraw.Draw(image).text((40, 40), f"{label} page {index + 1}", fill="black")
        pages.append(image)
    buffer = io.BytesIO()
    pages[0].save(buffer, format="PDF", save_all=True, append_images=pages[1:])
    return buffer.getvalue()


def test_pdf_parse_with_mocked_ocr_and_page_range(monkeypatch):
    from app.ocr import engine as ocr_engine

    calls: list[bytes] = []

    def fake_ocr(data: bytes) -> str:
        calls.append(data)
        return "勾股定理：a² + b² = c²"

    monkeypatch.setattr(ocr_engine, "_recognize_sync", fake_ocr)
    data = _image_pdf(3)
    md, total = asyncio.run(parse_document("doc.pdf", data))
    assert total == 3 and md.count("<!-- 第") == 3
    md2, total2 = asyncio.run(parse_document("doc.pdf", data, (2, 3)))
    assert total2 == 3 and md2.count("<!-- 第 2 页 -->") == 1 and "第 1 页" not in md2
    md3, _ = asyncio.run(parse_document("doc.pdf", data, (3, 2) if False else (2, 2)))
    assert "第 2 页" in md3
    try:
        asyncio.run(parse_document("doc.pdf", data, (9, 12)))
        raise AssertionError("应当报页码超范围")
    except ValueError:
        pass


def test_guess_doc_kind():
    assert service.guess_doc_kind("18北京中考数学试卷答案.pdf") == "answer"
    assert service.guess_doc_kind("2018河南中考数学.pdf") == "paper"
    assert service.guess_doc_kind("勾股定理讲义.md") == "notes"


# ---------- 核对流程与接口 ----------

def _ingest_text(filename: str, content: str, pages: str = "") -> str:
    resp = client.post(
        "/api/kb/documents",
        files={"file": (filename, content.encode("utf-8"), "text/plain")},
        data={"pages": pages},
    )
    assert resp.status_code == 200
    doc_id = resp.json()["id"]
    asyncio.run(service.ingest(doc_id, filename, content.encode("utf-8")))
    return doc_id


def test_kb_document_flow_and_review():
    doc_id = _ingest_text("讲义notes.txt", DOC_MD)
    doc = client.get(f"/api/kb/documents/{doc_id}").json()
    assert doc["status"] == "review" and doc["doc_kind"] == "notes"

    review = client.get(f"/api/kb/documents/{doc_id}/review").json()
    assert review["status"] == "review" and len(review["chunks"]) >= 2

    # 草稿状态不参与检索
    assert not asyncio.run(service.retrieve(QUERY))

    # 保存修改：删掉一块、改一块、补一块
    kept = review["chunks"][:1]
    payload = [
        {
            "kind": "section",
            "title": "勾股定理",
            "text": kept[0]["text"] + "\n人工补充：斜边最长。",
        },
        {"kind": "section", "title": "新块", "text": "3、4、5 是一组勾股数，可直接代入检验。"},
    ]
    saved = client.put(f"/api/kb/documents/{doc_id}/chunks", json={"chunks": payload})
    assert saved.status_code == 200
    assert len(saved.json()["chunks"]) == 2

    # 未核对状态不能确认两次之外的动作：ready 状态下 PUT 应被拒
    confirm = client.post(f"/api/kb/documents/{doc_id}/confirm")
    assert confirm.status_code == 200
    body = confirm.json()
    assert body["status"] == "ready" and body["warning"]

    assert asyncio.run(service.retrieve(QUERY))
    hits = db.search_kb_chunks([QUERY], None, 0.0, 0.4, 3)
    assert hits and "勾股" in hits[0]["text"]

    # reopen 回到待核对；ready 状态重复 reopen 被 409 拒绝——先确认一次
    reopened = client.post(f"/api/kb/documents/{doc_id}/reopen")
    assert reopened.status_code == 200 and reopened.json()["status"] == "review"
    assert client.post(f"/api/kb/documents/{doc_id}/reopen").status_code == 409
    assert client.post(f"/api/kb/documents/{doc_id}/confirm").status_code == 200
    assert client.put(
        f"/api/kb/documents/{doc_id}/chunks", json={"chunks": payload}
    ).status_code == 409

    assert client.delete(f"/api/kb/documents/{doc_id}").status_code == 200
    assert client.get(f"/api/kb/documents/{doc_id}").status_code == 404


def test_resplit_and_page_range_upload(monkeypatch):
    from app.ocr import engine as ocr_engine

    monkeypatch.setattr(ocr_engine, "_recognize_sync", lambda data: "3.解方程 x+1=2")
    resp = client.post(
        "/api/kb/documents",
        files={"file": ("迷你试卷.pdf", _image_pdf(2, "mini-paper"), "application/pdf")},
        data={"pages": "2"},
    )
    assert resp.status_code == 200
    doc_id = resp.json()["id"]
    try:
        # 上传接口本身只登记；等后台任务或同步跑一遍
        asyncio.run(service.ingest(doc_id, "迷你试卷.pdf", _image_pdf(2, "mini-paper"), (2, 2)))
        review = client.get(f"/api/kb/documents/{doc_id}/review").json()
        assert review["doc_kind"] == "paper" and review["pages"] == 2
        assert any(c["q_from"] == 3 for c in review["chunks"])

        # 页图接口：第 1 页可取（按原始文档页码），第 3 页 404
        page = client.get(f"/api/kb/documents/{doc_id}/pages/1")
        assert page.status_code == 200 and page.headers["content-type"] == "image/png"
        assert client.get(f"/api/kb/documents/{doc_id}/pages/3").status_code == 404

        # 改类型重新切分
        resplit = client.post(f"/api/kb/documents/{doc_id}/resplit", json={"doc_kind": "notes"})
        assert resplit.status_code == 200
        assert resplit.json()["doc_kind"] == "notes"
        assert all(c["kind"] == "section" for c in resplit.json()["chunks"])
    finally:
        cleanup_doc(doc_id)


def test_page_range_validation():
    resp = client.post(
        "/api/kb/documents",
        files={"file": ("notes.txt", DOC_MD.encode("utf-8"), "text/plain")},
        data={"pages": "abc"},
    )
    assert resp.status_code == 400
    resp = client.post(
        "/api/kb/documents",
        files={"file": ("notes.txt", DOC_MD.encode("utf-8"), "text/plain")},
        data={"pages": "5-2"},
    )
    assert resp.status_code == 400


def test_unsupported_type_rejected():
    resp = client.post(
        "/api/kb/documents", files={"file": ("doc.docx", b"x", "application/octet-stream")}
    )
    assert resp.status_code == 400


def test_upload_doc_kind_override_and_invalid():
    """上传时可指定类型覆盖文件名自动判断；非法类型报 400。"""
    resp = client.post(
        "/api/kb/documents",
        files={"file": ("试卷样式的名字.pdf", _image_pdf(1, "kind-check"), "application/pdf")},
        data={"pages": "", "doc_kind": "notes"},
    )
    assert resp.status_code == 200
    doc_id = resp.json()["id"]
    asyncio.run(service.ingest(doc_id, "试卷样式的名字.pdf", _image_pdf(1, "kind-check")))
    doc = client.get(f"/api/kb/documents/{doc_id}").json()
    assert doc["doc_kind"] == "notes"  # 名字像试卷但用户指定了讲义资料
    cleanup_doc(doc_id)
    assert client.post(
        "/api/kb/documents",
        files={"file": ("x.pdf", b"%PDF-1.4", "application/pdf")},
        data={"pages": "", "doc_kind": "circle"},
    ).status_code == 400


# ---------- 混合检索 ----------

def _fake_vector(text: str, dim: int = 16) -> np.ndarray:
    """确定性假向量：同文本同向量，用于绕开真实嵌入模型。"""
    digest = hashlib.md5(text.encode("utf-8")).digest()
    rng = np.random.default_rng(int.from_bytes(digest[:8], "big"))
    vector = rng.standard_normal(dim)
    return vector / np.linalg.norm(vector)


def _patch_embedder(monkeypatch):
    async def fake_embed(texts, is_query=False):
        return [_fake_vector(t) for t in texts]

    monkeypatch.setattr(embedder, "embed_texts", fake_embed)
    monkeypatch.setattr(embedder, "unavailable_reason", lambda: "")


def test_hybrid_search_with_vectors(monkeypatch):
    _patch_embedder(monkeypatch)
    doc_id = db_add_ready_doc(
        "向量检索卷.pdf",
        [
            {"kind": "question", "q_from": 1, "q_to": 1, "text": "计算 4sin45°+(π−2)⁰ 的值。"},
            {"kind": "question", "q_from": 2, "q_to": 2, "text": "解不等式组 3(x+1)>x−1。"},
            {"kind": "section", "title": "勾股定理", "text": "直角三角形两直角边的平方和等于斜边的平方。"},
        ],
    )
    try:
        # 精确同题：假向量下文本一致 → 向量 1.0，第 1 名命中
        hits = asyncio.run(service.retrieve("计算 4sin45°+(π−2)⁰ 的值。"))
        assert hits[0]["q_from"] == 1 and hits[0]["vec_score"] >= 0.99
        # 词面：含足够共同字面的块即使无向量也入围
        hits = db.search_kb_chunks(["解不等式组 3(x+1)>x−1 的问题"], None, 0.0, 0.30, 3)
        assert hits and hits[0]["q_from"] == 2 and hits[0]["cont_score"] >= 0.30
        # 向量过闸：字面差异大但假向量相同的查询……同文本才同向量，
        # 这里改用一个高维构造向量直接命中块 3
        target = _fake_vector("直角三角形两直角边的平方和等于斜边的平方。")
        hits = db.search_kb_chunks(["完全不同的问法"], [target], 0.60, 0.30, 3)
        assert hits[0]["title"] == "勾股定理"
    finally:
        cleanup_doc(doc_id)


def db_add_ready_doc(filename: str, chunks: list[dict], doc_id: str = "kb-test",
                     doc_kind: str = "paper") -> str:
    """直接登记一个已入库文档并写入块（含向量），供检索类测试使用。"""
    _patchless_add(doc_id, filename, doc_kind)
    db.replace_kb_chunks(doc_id, chunks)
    import app.kb.embedder as emb

    vectors = {}
    for chunk in db.get_kb_chunks(doc_id):
        vectors[chunk["seq"]] = _fake_vector(chunk["text"])
    db.set_chunk_embeddings(doc_id, vectors)
    db.update_kb_document(doc_id, status="ready")
    return doc_id


def _patchless_add(doc_id: str, filename: str, doc_kind: str) -> None:
    db.add_kb_document(doc_id, filename, "pdf", 100, doc_kind)


# ---------- 配对与解析带出 ----------

def test_pairing_and_analysis():
    paper_id = "kb-pair-p"
    answer_id = "kb-pair-a"
    db_add_ready_doc(
        "配套试卷.pdf",
        [
            {"kind": "question", "q_from": 17, "q_to": 17, "text": "17.根据小东设计的尺规作图过程，补全图形并完成证明。"},
            {"kind": "question", "q_from": 18, "q_to": 18, "text": "18.计算 4sin45° 的值。"},
        ],
        doc_id=paper_id,
        doc_kind="paper",
    )
    db_add_ready_doc(
        "配套答案.pdf",
        [
            {"kind": "answer", "q_from": 1, "q_to": 16, "text": "选择题答案表（表格未识别）"},
            {"kind": "answer", "q_from": 17, "q_to": 17, "text": "17.解答：作图步骤与证明过程详解。"},
            {"kind": "answer", "q_from": 18, "q_to": 18, "text": "18.解答：原式 = 2√2 − 1。"},
        ],
        doc_id=answer_id,
        doc_kind="answer",
    )
    try:
        # 配对接口：类型校验与状态校验
        assert client.put(
            f"/api/kb/documents/{paper_id}/answer", json={"answer_doc_id": paper_id}
        ).status_code == 400
        assert client.put(
            f"/api/kb/documents/{answer_id}/answer", json={"answer_doc_id": paper_id}
        ).status_code == 400
        ok = client.put(f"/api/kb/documents/{paper_id}/answer", json={"answer_doc_id": answer_id})
        assert ok.status_code == 200 and ok.json()["answer_doc_id"] == answer_id
        listing = client.get("/api/kb/documents").json()
        paired = next(d for d in listing if d["id"] == paper_id)
        assert paired["answer_filename"] == "配套答案.pdf"

        # 同题检索带出解析
        hits, analysis = asyncio.run(
            service.retrieve_with_analysis("17.根据小东设计的尺规作图过程，补全图形并完成证明。")
        )
        assert analysis and "作图步骤" in analysis["text"]
        assert analysis["locator"] == "第 17 题"

        # 相近题也会带出解析：题 1 的文字与块 18 几乎一致，按语义取到第 18 题解析
        _, analysis_near = asyncio.run(
            service.retrieve_with_analysis("1.计算 4sin45° 的值。")
        )
        assert analysis_near and analysis_near["locator"] == "第 18 题"

        # 题号范围块查找
        blocks = db.find_kb_answer_chunks(answer_id, 8)
        assert blocks and blocks[0]["q_from"] == 1 and blocks[0]["q_to"] == 16

        # 删除答案文档后配对自动清空
        client.delete(f"/api/kb/documents/{answer_id}")
        assert db.get_kb_document(paper_id)["answer_doc_id"] is None
    finally:
        cleanup_doc(paper_id)


# ---------- 迁移与解题注入 ----------

def test_legacy_db_migration(tmp_path):
    """旧结构库启动时补列并作废存量文档，重复执行幂等。"""
    data_dir = tmp_path / "data"
    db_dir = data_dir / "db"
    db_dir.mkdir(parents=True)
    db_file = db_dir / "gauss.db"
    conn = __import__("sqlite3").connect(db_file)
    conn.executescript(
        """
        CREATE TABLE kb_documents (
            id TEXT PRIMARY KEY, filename TEXT NOT NULL, file_type TEXT NOT NULL,
            size INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'pending',
            error TEXT NOT NULL DEFAULT '', markdown TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE kb_chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
            seq INTEGER NOT NULL, text TEXT NOT NULL, normalized TEXT NOT NULL,
            created_at TEXT NOT NULL);
        INSERT INTO kb_documents VALUES ('d1', '旧文档.pdf', 'pdf', 10, 'ready', '', '旧正文', 't', 't');
        INSERT INTO kb_chunks (doc_id, seq, text, normalized, created_at)
            VALUES ('d1', 1, '旧块', '旧块', 't');
        """
    )
    conn.commit()
    conn.close()
    backend_root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    script = textwrap.dedent(
        """
        import os, sys
        os.environ["GAUSS_DATA"] = sys.argv[1]
        os.environ.setdefault("GAUSS_EMBED", "0")
        sys.path.insert(0, sys.argv[2])
        from app.store import db
        cols = {r[1] for r in db._connect().execute("PRAGMA table_info(kb_documents)")}
        assert "doc_kind" in cols and "answer_doc_id" in cols and "pages" in cols
        ccols = {r[1] for r in db._connect().execute("PRAGMA table_info(kb_chunks)")}
        assert {"kind", "q_from", "q_to", "title", "page_from", "page_to", "embedding"} <= ccols
        status, error = db._connect().execute("SELECT status, error FROM kb_documents").fetchone()
        assert status == "failed" and "重新上传" in error
        assert db._connect().execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0] == 0
        # 幂等：再开一次不炸
        db._CONN = None
        db._connect()
        print("ok")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script, str(data_dir), backend_root],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_solve_injects_kb_reference(monkeypatch):
    """题库未命中的新题：检索到知识块时 done 事件带 kb_used 与来源。"""
    from test_agent_loop import FakeClient, content_chunk

    doc_id = "kb-test-1"
    db.add_kb_document(doc_id, "notes.txt", "text", 100, "notes")
    db.replace_kb_chunks(
        doc_id,
        [{"kind": "section", "title": "勾股定理", "text": "勾股定理：直角三角形两直角边的平方和等于斜边的平方。"}],
    )
    db.update_kb_document(doc_id, status="ready")

    model_client = FakeClient([[content_chunk("## 答案\n斜边为 5。")]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (model_client, "m"))
    events = asyncio.run(collect(solve_stream(QUERY, None, None, None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["kb_used"] is True
    assert done["data"]["kb_refs"] == [
        {"document": "notes.txt", "locator": "勾股定理", "kind": "section"}
    ]
    assert done["data"]["reused"] is False
    cleanup_doc(doc_id)


def test_solve_with_analysis_injected(monkeypatch):
    """命中试卷题且已配对时，参考资料第一条是同题解析。

    题目文本用本测试独有的：与前面用例撞题会命中题库精确复用，
    复用路径不检索知识库（那是缓存语义，不是缺陷）。
    """
    from test_agent_loop import FakeClient, content_chunk

    _patch_embedder(monkeypatch)
    question = "已知直角三角形的两条直角边分别为 6 和 8，求斜边的长度。"
    paper_id = "kb-solve-p"
    answer_id = "kb-solve-a"
    db_add_ready_doc(
        "解题卷.pdf",
        [{"kind": "question", "q_from": 19, "q_to": 19, "text": question}],
        doc_id=paper_id,
    )
    db_add_ready_doc(
        "解题答案.pdf",
        [{"kind": "answer", "q_from": 19, "q_to": 19, "text": "19.解答：斜边为 10，过程略。"}],
        doc_id=answer_id,
        doc_kind="answer",
    )
    db.set_kb_answer(paper_id, answer_id)
    try:
        model_client = FakeClient([[content_chunk("## 答案\n斜边为 10。")]])
        monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (model_client, "m"))
        events = asyncio.run(collect(solve_stream(question, None, None, None)))
        done = [ev for ev in events if ev["event"] == "done"][0]
        assert done["data"]["kb_used"] is True
        kinds = [ref["kind"] for ref in done["data"]["kb_refs"]]
        assert kinds[0] == "answer"
        assert any(ref["locator"] == "第 19 题" for ref in done["data"]["kb_refs"])
    finally:
        cleanup_doc(paper_id)
        cleanup_doc(answer_id)

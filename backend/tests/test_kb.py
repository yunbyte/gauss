"""知识库测试：包含度检索、解析分派、切块、接口流转与解题注入。"""

import asyncio
import io

from fastapi.testclient import TestClient

from app.kb import service
from app.kb.chunker import split_chunks
from app.kb.parse import file_type_of, parse_document
from app.agent.solver import solve_stream
from app.main import app
from app.store import db
from app.store.similarity import containment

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


def test_containment_scores():
    assert containment(QUERY, "直角三角形中，两直角边的平方和等于斜边的平方。") > 0.4
    assert containment(QUERY, "今天天气很好，适合出门散步。") < 0.2


def test_chunker_keeps_heading_and_formula():
    md = "## 勾股定理\n\n公式：$$a^2 + b^2 = c^2$$\n\n斜边是最长边。\n\n" + "长段落内容。" * 150
    chunks = split_chunks(md)
    assert any("勾股定理" in c for c in chunks)
    assert any("$$a^2 + b^2 = c^2$$" in c for c in chunks)
    assert all(len(c) <= 620 for c in chunks)


def test_parse_dispatch():
    assert file_type_of("讲义.md") == "text"
    assert file_type_of("试卷.pdf") == "pdf"
    md = asyncio.run(parse_document("notes.md", "斜边与勾股定理".encode("utf-8")))
    assert "勾股" in md


def test_pdf_parse_with_mocked_ocr(monkeypatch):
    from PIL import Image

    from app.ocr import engine as ocr_engine

    buffer = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(buffer, format="PDF")
    monkeypatch.setattr(
        ocr_engine, "_recognize_sync", lambda data: "勾股定理：a² + b² = c²"
    )
    md = asyncio.run(parse_document("doc.pdf", buffer.getvalue()))
    assert "勾股定理" in md


def test_kb_document_flow():
    resp = client.post(
        "/api/kb/documents", files={"file": ("notes.txt", DOC_MD.encode("utf-8"), "text/plain")}
    )
    assert resp.status_code == 200
    doc_id = resp.json()["id"]
    # 上传接口只登记并把解析丢进后台任务；测试里直接同步解析一次
    asyncio.run(service.ingest(doc_id, "notes.txt", DOC_MD.encode("utf-8")))

    doc = client.get(f"/api/kb/documents/{doc_id}").json()
    assert doc["status"] == "ready" and doc["chunk_count"] > 0

    hits = db.find_kb_chunks(QUERY, 2, 0.4)
    assert hits and "勾股" in hits[0]["text"]
    assert service.retrieve(QUERY)

    assert client.delete(f"/api/kb/documents/{doc_id}").status_code == 200
    assert client.get(f"/api/kb/documents/{doc_id}").status_code == 404


def test_unsupported_type_rejected():
    resp = client.post(
        "/api/kb/documents", files={"file": ("doc.docx", b"x", "application/octet-stream")}
    )
    assert resp.status_code == 400


def test_solve_injects_kb_reference(monkeypatch):
    """题库未命中的新题：检索到知识块时 done 事件带 kb_used 标记。"""
    from test_agent_loop import FakeClient, content_chunk

    doc_id = "kb-test-1"
    db.add_kb_document(doc_id, "notes.txt", "text", 100)
    db.replace_kb_chunks(doc_id, ["勾股定理：直角三角形两直角边的平方和等于斜边的平方。"])
    db.update_kb_document(doc_id, status="ready")

    model_client = FakeClient([[content_chunk("## 答案\n斜边为 5。")]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (model_client, "m"))
    events = asyncio.run(collect(solve_stream(QUERY, None, None, None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["kb_used"] is True
    assert done["data"]["reused"] is False

"""知识库接口：上传、列表、详情、删除与核对流程。

上传只做登记与落盘，解析在后台任务中执行；解析完成的文档进入
待核对（review）状态，人工确认后才建向量索引并参与检索。核对流程
的接口成对出现：review 取数据，chunks 保存修改，confirm 确认入库，
reopen 让已入库文档回到核对。
"""

from __future__ import annotations

import asyncio
import io
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.kb import service
from app.kb.parse import SUPPORTED_EXTS
from app.store import db
from app.store.db import DATA_DIR

router = APIRouter(prefix="/api/kb")

_MAX_BYTES = 20 * 1024 * 1024
_KB_DIR = DATA_DIR / "kb"
_PAGES_DIR = _KB_DIR / "pages"


def _ext_of(filename: str | None) -> str:
    return Path(filename or "").suffix.lower()


def _parse_page_range(pages: str) -> tuple[int, int] | None:
    """「9-17」或单页「9」形式的页码范围；空串为 None，格式错误或倒序报 400。"""
    pages = (pages or "").strip()
    if not pages:
        return None
    parts = pages.replace("～", "-").replace("—", "-").split("-")
    if not all(p.strip().isdigit() for p in parts) or len(parts) > 2:
        raise HTTPException(status_code=400, detail="页码范围格式应为「起始页-结束页」，如 9-17")
    numbers = [int(p) for p in parts]
    if len(numbers) == 1:
        numbers = [numbers[0], numbers[0]]
    start, end = numbers
    if start < 1 or end < start:
        raise HTTPException(status_code=400, detail="页码范围无效：起始页需为正数且不大于结束页")
    return start, end


def _require_document(doc_id: str) -> dict:
    doc = db.get_kb_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    return doc


def _require_status(doc: dict, *statuses: str) -> None:
    if doc["status"] not in statuses:
        current = service.status_label(doc["status"])
        allowed = " 或 ".join(service.status_label(s) for s in statuses)
        raise HTTPException(status_code=409, detail=f"文档当前为{current}，需处于{allowed}状态")


@router.post("/documents")
async def upload_document(
    file: UploadFile = File(...),
    pages: str = Form(""),
    doc_kind: str = Form(""),
) -> dict:
    """上传知识文档：登记后交给后台解析，完成后进入待核对状态。

    doc_kind 可由用户指定（paper/answer/notes），留空按文件名自动判断；
    类型决定切块方式，核对界面里仍可修改。
    """
    data = await file.read()
    if len(data) > _MAX_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 20MB 上限")
    ext = _ext_of(file.filename)
    if ext not in SUPPORTED_EXTS:
        raise HTTPException(
            status_code=400, detail=f"仅支持 {', '.join(sorted(SUPPORTED_EXTS))} 格式"
        )
    page_range = _parse_page_range(pages)
    doc_id = uuid.uuid4().hex[:12]
    _KB_DIR.mkdir(parents=True, exist_ok=True)
    (_KB_DIR / f"{doc_id}{ext}").write_bytes(data)
    filename = file.filename or f"doc{ext}"
    kind = doc_kind.strip() or service.guess_doc_kind(filename)
    if kind not in (service.KIND_PAPER, service.KIND_ANSWER, service.KIND_NOTES):
        raise HTTPException(status_code=400, detail="文档类型无效，应为 paper/answer/notes 或留空自动判断")
    db.add_kb_document(doc_id, filename, ext.lstrip("."), len(data), kind)
    asyncio.create_task(service.ingest(doc_id, filename, data, page_range))
    return {"id": doc_id, "status": "pending", "doc_kind": kind}


@router.get("/documents")
async def list_documents() -> list[dict]:
    """全部知识文档，含状态、块数与配对的答案文档。"""
    return db.list_kb_documents()


@router.get("/documents/{doc_id}")
async def get_document(doc_id: str) -> dict:
    """文档详情：解析出的 Markdown 与全部分块。"""
    doc = _require_document(doc_id)
    doc["chunks"] = db.get_kb_chunks(doc_id)
    return doc


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str) -> dict:
    """删除文档并级联清理块、落盘原件与页图缓存。"""
    if not db.delete_kb_document(doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    for leftover in _KB_DIR.glob(f"{doc_id}.*"):
        leftover.unlink(missing_ok=True)
    for page_image in _PAGES_DIR.glob(f"{doc_id}-*.png"):
        page_image.unlink(missing_ok=True)
    return {"ok": True}


class ChunkIn(BaseModel):
    """核对界面回传的单个块。"""

    kind: str = ""
    q_from: int | None = None
    q_to: int | None = None
    title: str = ""
    page_from: int | None = None
    page_to: int | None = None
    text: str = ""


class ChunksPayload(BaseModel):
    chunks: list[ChunkIn] = Field(min_length=1)


class DocKindPayload(BaseModel):
    doc_kind: str


class AnswerPayload(BaseModel):
    answer_doc_id: str | None = None


@router.get("/documents/{doc_id}/review")
async def get_review(doc_id: str) -> dict:
    """核对页数据：文档信息、全部草稿块与可疑标记。"""
    _require_document(doc_id)
    review = service.build_review(doc_id)
    if review is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return review


@router.put("/documents/{doc_id}/chunks")
async def put_chunks(doc_id: str, payload: ChunksPayload) -> dict:
    """保存核对界面的整份块列表，返回重算可疑标记后的数据。"""
    doc = _require_document(doc_id)
    _require_status(doc, "review")
    chunks = [
        {
            "kind": item.kind,
            "q_from": item.q_from,
            "q_to": item.q_to,
            "title": item.title,
            "page_from": item.page_from,
            "page_to": item.page_to,
            "text": item.text,
        }
        for item in payload.chunks
    ]
    db.replace_kb_chunks(doc_id, chunks)
    return service.build_review(doc_id)


@router.post("/documents/{doc_id}/resplit")
async def resplit_document(doc_id: str, payload: DocKindPayload) -> dict:
    """改文档类型后重新切分，用已存的识别文本，不重新识别。"""
    doc = _require_document(doc_id)
    _require_status(doc, "review")
    if payload.doc_kind not in (service.KIND_PAPER, service.KIND_ANSWER, service.KIND_NOTES):
        raise HTTPException(status_code=400, detail="文档类型无效")
    review = service.resplit(doc_id, payload.doc_kind)
    if review is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return review


@router.post("/documents/{doc_id}/confirm")
async def confirm_document(doc_id: str) -> dict:
    """确认入库：计算各块向量后转 ready，开始参与检索。"""
    doc = _require_document(doc_id)
    _require_status(doc, "review")
    return await service.confirm(doc_id)


@router.post("/documents/{doc_id}/reopen")
async def reopen_document(doc_id: str) -> dict:
    """已入库文档回到待核对状态；再次确认时重算向量。"""
    doc = _require_document(doc_id)
    _require_status(doc, "ready")
    db.update_kb_document(doc_id, status="review")
    return service.build_review(doc_id)


@router.get("/documents/{doc_id}/pages/{page}")
async def get_document_page(doc_id: str, page: int) -> Response:
    """第 page 页原图（PNG）；PDF 现场渲染，首次渲染后缓存到磁盘。"""
    doc = _require_document(doc_id)
    original = _KB_DIR / f"{doc_id}.{doc['file_type']}"
    if doc["file_type"] != "pdf" or not original.exists():
        raise HTTPException(status_code=404, detail="该文档没有原始页面图")
    if page < 1 or (doc.get("pages") and page > doc["pages"]):
        raise HTTPException(status_code=404, detail="页码超出范围")
    _PAGES_DIR.mkdir(parents=True, exist_ok=True)
    cached = _PAGES_DIR / f"{doc_id}-{page}.png"
    if not cached.exists():
        import pypdfium2 as pdfium

        render = pdfium.PdfDocument(original)[page - 1].render(scale=2.0)
        buffer = io.BytesIO()
        render.to_pil().save(buffer, format="PNG")
        cached.write_bytes(buffer.getvalue())
    return Response(content=cached.read_bytes(), media_type="image/png")


@router.put("/documents/{doc_id}/answer")
async def set_answer_document(doc_id: str, payload: AnswerPayload) -> dict:
    """设置或清除试卷配对的答案文档（答案文档需已入库）。"""
    doc = _require_document(doc_id)
    if doc["doc_kind"] != service.KIND_PAPER:
        raise HTTPException(status_code=400, detail="只有试卷类型可以配对答案")
    if payload.answer_doc_id is not None:
        answer = _require_document(payload.answer_doc_id)
        if answer["doc_kind"] != service.KIND_ANSWER:
            raise HTTPException(status_code=400, detail="配对对象的类型须为答案解析")
        if answer["status"] != "ready":
            raise HTTPException(status_code=409, detail="答案文档尚未确认入库")
    db.set_kb_answer(doc_id, payload.answer_doc_id)
    return db.get_kb_document(doc_id)

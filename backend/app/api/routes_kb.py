"""知识库接口：文档上传、列表、详情与删除。

上传只做登记与落盘，解析在后台任务中执行，前端轮询列表获取
状态；解析与切块的规则见 app/kb。
"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

from app.kb import service
from app.kb.parse import SUPPORTED_EXTS
from app.store import db
from app.store.db import DATA_DIR

router = APIRouter(prefix="/api/kb")

_MAX_BYTES = 20 * 1024 * 1024
_KB_DIR = DATA_DIR / "kb"


def _ext_of(filename: str | None) -> str:
    return Path(filename or "").suffix.lower()


@router.post("/documents")
async def upload_document(file: UploadFile = File(...)) -> dict:
    """上传知识文档：登记后交给后台解析，前端轮询列表取状态。"""
    data = await file.read()
    if len(data) > _MAX_BYTES:
        raise HTTPException(status_code=400, detail="文件超过 20MB 上限")
    ext = _ext_of(file.filename)
    if ext not in SUPPORTED_EXTS:
        raise HTTPException(
            status_code=400, detail=f"仅支持 {', '.join(sorted(SUPPORTED_EXTS))} 格式"
        )
    doc_id = uuid.uuid4().hex[:12]
    _KB_DIR.mkdir(parents=True, exist_ok=True)
    (_KB_DIR / f"{doc_id}{ext}").write_bytes(data)
    db.add_kb_document(doc_id, file.filename or f"doc{ext}", ext.lstrip("."), len(data))
    asyncio.create_task(service.ingest(doc_id, file.filename or "", data))
    return {"id": doc_id, "status": "pending"}


@router.get("/documents")
async def list_documents() -> list[dict]:
    """全部知识文档，含状态与块数。"""
    return db.list_kb_documents()


@router.get("/documents/{doc_id}")
async def get_document(doc_id: str) -> dict:
    """文档详情：解析出的 Markdown 与全部分块。"""
    doc = db.get_kb_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    doc["chunks"] = db.get_kb_chunks(doc_id)
    return doc


@router.delete("/documents/{doc_id}")
async def delete_document(doc_id: str) -> dict:
    """删除文档并级联清理块与落盘原件。"""
    if not db.delete_kb_document(doc_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    for leftover in _KB_DIR.glob(f"{doc_id}.*"):
        leftover.unlink(missing_ok=True)
    return {"ok": True}

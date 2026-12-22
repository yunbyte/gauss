"""讲解语音路由：生成、查询与删除（每条解答一版语音）。

生成幂等：已有语音时直接返回既有版本，不再重复合成。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException

from app.store import db
from app.tts import engine
from app.tts.rewriter import rewrite_speech

router = APIRouter(prefix="/api", tags=["speech"])


def _speech_row_or_404(message_id: int):
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    return row


def _versions_of(message_id: int) -> list[dict]:
    versions = []
    for item in db.list_speeches(message_id):
        versions.append({**item, "url": f"/api/media/{item['path']}"})
    return versions


@router.post("/messages/{message_id}/speech")
async def create_speech(message_id: int) -> dict:
    """生成讲解音频；已生成过时直接返回既有版本，不再合成。"""
    row = _speech_row_or_404(message_id)
    existing = db.list_speeches(message_id)
    if existing:
        return {"versions": _versions_of(message_id)}
    relative = f"speech/{uuid.uuid4().hex[:12]}.wav"
    path = db.MEDIA_DIR / relative
    try:
        segments = await rewrite_speech(row.content)
        await engine.synthesize(segments, path)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"语音生成失败：{exc}") from exc
    db.add_speech(message_id, relative)
    return {"versions": _versions_of(message_id)}


@router.get("/messages/{message_id}/speech")
async def list_speech(message_id: int) -> dict:
    """某条解答消息的语音版本（至多一版），最新在前。"""
    _speech_row_or_404(message_id)
    return {"versions": _versions_of(message_id)}

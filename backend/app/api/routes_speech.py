"""讲解语音路由：生成口播稿、合成音频并返回播放地址。

生成是幂等的：音频文件以消息 ID 命名，已存在时直接返回地址。
仅助手消息有朗读。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.store import db
from app.tts import engine
from app.tts.rewriter import rewrite_speech

router = APIRouter(prefix="/api", tags=["speech"])


def _speech_path(message_id: int):
    return engine.SPEECH_DIR / f"{message_id}.wav"


def _speech_url(message_id: int) -> str:
    return f"/api/media/speech/{message_id}.wav"


@router.post("/messages/{message_id}/speech")
async def create_speech(message_id: int) -> dict:
    """生成讲解音频，返回播放地址；已生成过则直接返回。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    path = _speech_path(message_id)
    if not path.exists():
        try:
            segments = await rewrite_speech(row.content)
            await engine.synthesize(segments, path)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"语音生成失败：{exc}") from exc
    return {"url": _speech_url(message_id)}


@router.get("/messages/{message_id}/speech")
async def get_speech(message_id: int) -> dict:
    """查询已生成的音频地址，不触发生成。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    if not _speech_path(message_id).exists():
        raise HTTPException(status_code=404, detail="音频尚未生成")
    return {"url": _speech_url(message_id)}

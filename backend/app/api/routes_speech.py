"""讲解语音路由：生成口播稿、合成音频并返回播放地址。

产物按答案文本哈希内容寻址（data/media/speech/{答案哈希}.wav），
同一份解答跨会话共享音频；生成幂等，已存在直接返回地址。
仅助手消息有朗读。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.store import db
from app.tts import engine
from app.tts.rewriter import rewrite_speech

router = APIRouter(prefix="/api", tags=["speech"])


def _speech_target(message_id: int):
    """按答案文本哈希定位音频文件；消息不存在或非解答时抛 404。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    path, url = engine.speech_file_for(row.content)
    return row, path, url


@router.post("/messages/{message_id}/speech")
async def create_speech(message_id: int) -> dict:
    """生成讲解音频，返回播放地址；已生成过则直接返回。"""
    row, path, url = _speech_target(message_id)
    if not path.exists():
        try:
            segments = await rewrite_speech(row.content)
            await engine.synthesize(segments, path)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"语音生成失败：{exc}") from exc
    return {"url": url}


@router.get("/messages/{message_id}/speech")
async def get_speech(message_id: int) -> dict:
    """查询已生成的音频地址，不触发生成。"""
    _, path, url = _speech_target(message_id)
    if not path.exists():
        raise HTTPException(status_code=404, detail="音频尚未生成")
    return {"url": url}

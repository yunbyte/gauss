"""会话路由：会话 CRUD、带会话的流式解题与媒体访问。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from app.agent.solver import solve_stream
from app.store import db

router = APIRouter(prefix="/api", tags=["sessions"])


@router.post("/sessions")
async def create_session() -> dict:
    """创建空会话，返回会话 ID。"""
    return {"id": db.create_session()}


@router.get("/sessions")
async def list_sessions() -> dict:
    """会话列表，按最近更新倒序。"""
    return {"sessions": db.list_sessions()}


@router.get("/sessions/{session_id}")
async def get_session(session_id: str) -> dict:
    """会话详情与全部消息。

    解答消息附带刷新恢复所需的多版本状态：全部语音版本与全部动画
    任务（含状态与成片地址），前端据此还原生成进度与历史版本。
    """
    sessions = {item["id"]: item for item in db.list_sessions()}
    if session_id not in sessions:
        raise HTTPException(status_code=404, detail="会话不存在")
    messages = []
    for row in db.get_messages(session_id):
        item = {
            "id": row.id,
            "role": row.role,
            "content": row.content,
            "image_url": f"/api/media/{row.image_path}" if row.image_path else "",
            "model": row.model,
            "created_at": row.created_at,
        }
        if row.role == "assistant":
            item["speeches"] = [
                {**v, "url": f"/api/media/{v['path']}"}
                for v in db.list_speeches(row.id)
            ]
            tasks = []
            for task in db.get_tasks_for_message(row.id):
                if task["video_path"]:
                    task["video_url"] = f"/api/media/{task['video_path']}"
                tasks.append(task)
            item["tasks"] = tasks
        messages.append(item)
    return {**sessions[session_id], "messages": messages}


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str) -> dict:
    """删除会话及全部关联数据：消息、图片、语音与动画文件一并清理。"""
    sessions = {item["id"]: item for item in db.list_sessions()}
    if session_id not in sessions:
        raise HTTPException(status_code=404, detail="会话不存在")
    files = db.delete_session(session_id)
    for relative in files:
        (db.MEDIA_DIR / relative).unlink(missing_ok=True)
    return {"deleted": session_id}


@router.post("/sessions/{session_id}/solve")
async def solve_in_session(
    session_id: str,
    text: str = Form(""),
    image: UploadFile | None = File(None),
    model: str = Form(""),
) -> StreamingResponse:
    """在会话内提交题目，SSE 流式返回解题过程。

    事件类型：stage（阶段切换，图片识别完成时附带 OCR 文本）、
    delta（正文增量）、tool（工具调用通知）、done（完成，含会话与
    消息 ID）、error（失败）。
    """
    if not db.session_exists(session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    image_bytes = await image.read() if image else None
    if not text.strip() and not image_bytes:
        raise HTTPException(status_code=400, detail="题目为空：请输入文字或上传图片")
    if image_bytes and image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="仅支持图片文件")

    async def event_source() -> AsyncIterator[str]:
        async for ev in solve_stream(text.strip(), image_bytes, model or None, session_id):
            data = json.dumps(ev["data"], ensure_ascii=False)
            yield f"event: {ev['event']}\ndata: {data}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# 媒体文件按后缀给出正确的 Content-Type，浏览器才能预览图片、播放音频与视频
_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".wav": "audio/wav",
    ".mp4": "video/mp4",
}


@router.get("/media/{path:path}")
async def media(path: str) -> FileResponse:
    """按存储时返回的相对路径访问消息图片与讲解音频。"""
    target = db.resolve_media(path)
    if target is None:
        raise HTTPException(status_code=404, detail="文件不存在")
    media_type = _MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(target, media_type=media_type)

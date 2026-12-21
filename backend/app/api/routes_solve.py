"""解题路由：SSE 流式解题与模型清单。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import StreamingResponse

from app.agent.solver import solve_stream
from app.config import settings

router = APIRouter(prefix="/api", tags=["solve"])


@router.get("/models")
async def list_models() -> dict:
    """模型清单与密钥状态，供前端模型切换下拉框。"""
    providers = settings.provider_status()
    return {
        "default": settings.default_model,
        "models": [
            {
                "alias": entry.alias,
                "model": entry.model,
                "provider": entry.provider,
                "available": providers.get(entry.provider, False),
            }
            for entry in settings.models.values()
        ],
    }


@router.post("/solve")
async def solve(
    text: str = Form(""),
    image: UploadFile | None = File(None),
    model: str = Form(""),
) -> StreamingResponse:
    """提交题目，SSE 流式返回解题过程。

    事件类型：stage（阶段切换，图片识别完成时附带 OCR 文本）、
    delta（正文增量）、done（完成）、error（失败）。
    """
    image_bytes = await image.read() if image else None
    if not text.strip() and not image_bytes:
        raise HTTPException(status_code=400, detail="题目为空：请输入文字或上传图片")
    if image_bytes and image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="仅支持图片文件")

    async def event_source() -> AsyncIterator[str]:
        async for ev in solve_stream(text.strip(), image_bytes, model or None):
            data = json.dumps(ev["data"], ensure_ascii=False)
            yield f"event: {ev['event']}\ndata: {data}\n\n"

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

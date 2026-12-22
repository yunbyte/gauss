"""动画路由：创建渲染任务与查询任务状态。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException

from app.anim.pipeline import run_task, video_url
from app.store import db

router = APIRouter(prefix="/api", tags=["animation"])

# 持有后台任务引用，避免被垃圾回收
_BACKGROUND: set[asyncio.Task] = set()


@router.post("/messages/{message_id}/animation")
async def create_animation(message_id: int) -> dict:
    """为解答消息创建动画渲染任务，立即返回任务 ID。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    task_id = db.create_task(message_id)
    task = asyncio.create_task(run_task(task_id, message_id, None))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return {"task_id": task_id}


@router.get("/tasks/{task_id}")
async def get_task(task_id: int) -> dict:
    """任务状态与进度。成功时附带视频地址。"""
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["video_path"]:
        task["video_url"] = video_url(task_id)
    return task

"""讲题视频路由：创建任务、查询进度与删除。

生成幂等：已有成功成片或进行中任务时直接返回既有任务，不重复排队。
渲染是分钟级后台任务，前端按任务 ID 轮询；stage 字段透出当前卡点
（storyboard/audio/render/fallback/subtitle），排队久时用户能看到
停在哪一步。
"""

from __future__ import annotations

import asyncio
import shutil

from fastapi import APIRouter, HTTPException

from app.store import db
from app.video.pipeline import run_video_task

router = APIRouter(prefix="/api", tags=["video"])

# 持有后台任务引用，避免被垃圾回收
_BACKGROUND: set[asyncio.Task] = set()


def _present(row: dict) -> dict:
    """成片路径转媒体访问地址。"""
    if row["video_path"]:
        row["video_url"] = f"/api/media/{row['video_path']}"
    return row


@router.post("/messages/{message_id}/video")
async def create_video(message_id: int) -> dict:
    """创建讲题视频任务；已有成功或进行中的任务时直接返回。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    latest = db.get_latest_video(message_id)
    if latest and latest["status"] in ("pending", "running", "success"):
        return _present(latest)
    video_id = db.create_video(message_id)
    task = asyncio.create_task(run_video_task(video_id, message_id, None))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return _present(db.get_video(video_id))


@router.get("/videos/{video_id}")
async def get_video(video_id: int) -> dict:
    """任务状态与当前阶段；成功时附带成片地址。"""
    video = db.get_video(video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return _present(video)


@router.get("/messages/{message_id}/videos")
async def list_videos(message_id: int) -> dict:
    """某条解答消息的视频任务（当前每条至多一版），最新在前。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        raise HTTPException(status_code=404, detail="消息不存在或不是解答消息")
    return {"videos": [_present(item) for item in db.get_videos_for_message(message_id)]}


@router.delete("/videos/{video_id}")
async def delete_video(video_id: int) -> dict:
    """删除视频任务（记录与任务目录一并清理）。"""
    path = db.delete_video(video_id)
    if path is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    shutil.rmtree((db.MEDIA_DIR / path).parent, ignore_errors=True)
    return {"deleted": video_id}

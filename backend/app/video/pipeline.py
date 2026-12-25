"""讲题视频任务编排：完整产物链与任务级状态落库。

两层结构。produce_full_video 是完整产物链——分镜 → 音轨 → 模板
渲染（失败重试一次后降级幻灯片保底）→ 字幕烧录 → 清理中间产物，
供任务层、冒烟脚本与批量验证共用；progress 回调透出阶段，前端
据此显示卡点。run_video_task 是任务级编排：把阶段与终态写进
videos 表，成片路径登记后由前端轮询获取。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path

from app.store import db
from app.video import audio, renderer, slides
from app.video.generator import generate_storyboard
from app.video.scene import build_scene_code
from app.video.subtitles import build_srt

# 模板渲染的重试次数；模板代码固定，失败多为环境类瞬态
MAX_RENDER_ATTEMPTS = 2


@dataclass
class VideoResult:
    """一次成片的产物：成片路径、分镜、段表与是否走了保底。"""

    video_path: Path
    storyboard: dict
    scene_times: list[dict]
    fallback: bool = False


async def produce_full_video(
    content: str,
    workdir: Path,
    model_alias: str | None = None,
    progress: Callable[[str], None] | None = None,
) -> VideoResult:
    """题目或解答文本 → 带语音与字幕的讲解视频成片。

    模板渲染连续失败自动降级幻灯片保底，分镜合法的前提下必然出片。
    成功后清理中间产物，任务目录只留成片。
    """
    progress = progress or (lambda stage: None)
    progress("storyboard")
    storyboard = await generate_storyboard(content, model_alias)
    progress("audio")
    track, scene_times = await audio.build_track(storyboard, workdir)
    progress("render")
    scene_code = build_scene_code(storyboard, scene_times)
    out_path = workdir / "lecture.mp4"
    fallback = False
    last_error = ""
    for attempt in range(1, MAX_RENDER_ATTEMPTS + 1):
        try:
            await renderer.render_video(scene_code, track, out_path)
            last_error = ""
            break
        except renderer.RenderError as exc:
            last_error = str(exc)
            print(f"[video] 模板渲染失败（第 {attempt} 次）：{exc}", flush=True)
    if last_error:
        fallback = True
        progress("fallback")
        print(f"[video] 模板渲染连续 {MAX_RENDER_ATTEMPTS} 次未成，降级幻灯片保底", flush=True)
        await slides.render_slides(storyboard, scene_times, track, out_path)

    progress("subtitle")
    srt_path = workdir / "subs.srt"
    srt_path.write_text(build_srt(storyboard, scene_times), encoding="utf-8")
    await renderer.burn_subtitles(out_path, srt_path)

    # 收尾：任务目录只留成片
    srt_path.unlink(missing_ok=True)
    track.unlink(missing_ok=True)
    for leftover in workdir.glob("scene-*.wav"):
        leftover.unlink(missing_ok=True)
    return VideoResult(
        video_path=out_path, storyboard=storyboard, scene_times=scene_times, fallback=fallback
    )


async def run_video_task(video_id: int, message_id: int, model_alias: str | None) -> None:
    """跑完整任务链。任何未捕获异常都落到 failed 状态。"""
    row = db.get_message(message_id)
    if row is None or row.role != "assistant":
        db.update_video(video_id, status="failed", error="消息不存在或不是解答消息")
        return
    task_dir = db.MEDIA_DIR / "video" / str(video_id)
    relative = f"video/{video_id}/lecture.mp4"
    try:
        db.update_video(video_id, status="running")

        def progress(stage: str) -> None:
            db.update_video(video_id, stage=stage)

        result = await produce_full_video(row.content, task_dir, model_alias, progress)
        db.update_video(
            video_id,
            status="success",
            stage="",
            video_path=relative,
            storyboard=json.dumps(result.storyboard, ensure_ascii=False),
        )
    except Exception as exc:  # noqa: BLE001 兜底落状态，不让任务无声消失
        # 完整堆栈进日志（任务表只存简短信息），排障需要定位到具体帧
        import traceback

        print(f"[video] 任务 {video_id} 失败：{exc}", flush=True)
        traceback.print_exc()
        db.update_video(video_id, status="failed", error=str(exc)[:500])

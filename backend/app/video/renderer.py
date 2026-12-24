"""讲题视频渲染沙箱：manim 画面渲染与 ffmpeg 嵌音合成。

与动画渲染同款约束：独立临时工作目录、subprocess 超时、RLIMIT_CPU
上限、单线程执行器串行排队。分两步走：模板场景代码渲染无声视频；
ffmpeg 把无声画面与主音轨合成成片，以音轨为准收尾（-shortest），
片尾驻留静音吸收两侧的帧取整误差。
"""

from __future__ import annotations

import asyncio
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.video.scene import SCENE_CLASS
from app.video.subtitles import BURN_STYLE

# 全片比单段动画长得多，超时相应放宽
RENDER_TIMEOUT_SECONDS = 600
MUX_TIMEOUT_SECONDS = 120
FPS = 15
RESOLUTION = "854,480"
# 子进程 CPU 秒上限
CPU_LIMIT_SECONDS = RENDER_TIMEOUT_SECONDS + 60

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-render")

# 常见异常类名，用于从 manim 的装饰性报错框里抽出真正的错误行
_ERROR_LINE = re.compile(
    r"\b(FileNotFoundError|RuntimeError|NameError|SyntaxError|TypeError|"
    r"ValueError|AttributeError|IndexError|KeyError|ZeroDivisionError|"
    r"ModuleNotFoundError|IndentationError|MemoryError)\b.*"
)


class RenderError(Exception):
    """渲染或合成失败，message 携带给任务层的错误摘要。"""


def _error_summary(result: subprocess.CompletedProcess) -> str:
    """从 manim 的装饰性报错输出里抽可用信息。"""
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    lines = [ln.strip() for ln in text.splitlines() if _ERROR_LINE.search(ln)]
    if lines:
        return "\n".join(lines[-4:])[:800]
    return text[-600:].strip() or f"manim 退出码 {result.returncode}"


def _limit_resources() -> None:
    """子进程启动前的 CPU 上限（POSIX）。"""
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS))


def _render_manim_sync(scene_code: str, silent_path: Path) -> None:
    """渲染无声视频到指定路径。"""
    workdir = Path(tempfile.mkdtemp(prefix="gauss-video-"))
    try:
        (workdir / "scene.py").write_text(scene_code, encoding="utf-8")
        media_dir = workdir / "media"
        command = [
            sys.executable,
            "-m",
            "manim",
            "-ql",
            "--media_dir",
            str(media_dir),
            "-v",
            "ERROR",
            "--fps",
            str(FPS),
            "-r",
            RESOLUTION,
            str(workdir / "scene.py"),
            SCENE_CLASS,
        ]
        try:
            result = subprocess.run(
                command,
                cwd=workdir,
                capture_output=True,
                text=True,
                timeout=RENDER_TIMEOUT_SECONDS,
                preexec_fn=_limit_resources,
            )
        except subprocess.TimeoutExpired as exc:
            raise RenderError(f"渲染超时（超过 {RENDER_TIMEOUT_SECONDS} 秒）") from exc
        if result.returncode != 0:
            raise RenderError(_error_summary(result))
        videos = sorted(media_dir.rglob(f"{SCENE_CLASS}.mp4"))
        if not videos:
            raise RenderError("渲染结束但没有产出视频文件")
        shutil.move(str(videos[0]), str(silent_path))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _mux_sync(silent_path: Path, track_path: Path, out_path: Path) -> None:
    """无声画面与主音轨合成成片；音频时钟优先，画面多余部分截掉。"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(silent_path),
        "-i",
        str(track_path),
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-shortest",
        str(out_path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=MUX_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"嵌音合成超时（超过 {MUX_TIMEOUT_SECONDS} 秒）") from exc
    if result.returncode != 0:
        raise RenderError(f"ffmpeg 合成失败：{(result.stderr or '')[-400:]}")


def _render_sync(scene_code: str, track_path: Path, out_path: Path) -> None:
    silent_path = out_path.parent / f"{out_path.stem}-silent.mp4"
    try:
        _render_manim_sync(scene_code, silent_path)
        _mux_sync(silent_path, track_path, out_path)
    finally:
        silent_path.unlink(missing_ok=True)


async def render_video(scene_code: str, track_path: Path, out_path: Path) -> None:
    """渲染无声画面并嵌音轨出成片，在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _render_sync, scene_code, track_path, out_path)


def _burn_sync(video_path: Path, srt_path: Path) -> None:
    """libass 字幕烧录，原地替换成片；路径经 cwd 相对化避免转义问题。"""
    workdir = video_path.parent
    burned = workdir / f"{video_path.stem}-sub.mp4"
    command = [
        "ffmpeg",
        "-y",
        "-i",
        video_path.name,
        "-vf",
        f"subtitles=filename={srt_path.name}:force_style='{BURN_STYLE}'",
        "-c:a",
        "copy",
        burned.name,
    ]
    try:
        result = subprocess.run(
            command, cwd=workdir, capture_output=True, text=True, timeout=MUX_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"字幕烧录超时（超过 {MUX_TIMEOUT_SECONDS} 秒）") from exc
    if result.returncode != 0:
        raise RenderError(f"字幕烧录失败：{(result.stderr or '')[-400:]}")
    burned.replace(video_path)


async def burn_subtitles(video_path: Path, srt_path: Path) -> None:
    """字幕烧录进成片，在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _burn_sync, video_path, srt_path)

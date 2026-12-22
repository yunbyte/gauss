"""动画渲染沙箱：manim 子进程在受限环境里渲染单个场景。

约束手段：独立临时工作目录、subprocess 超时、RLIMIT_CPU 上限。
渲染是分钟级 CPU 重活，经单线程执行器串行化，多任务排队而不是
互相抢核。内存不做 RLIMIT_AS 限制：上限会连坐 manim 拉起的 ffmpeg
子进程，编码期分配直接失败（实测 Errno 11）。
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

from app.store.db import MEDIA_DIR

# 渲染产物目录，文件名即幂等键（{任务ID}.mp4）
ANIM_DIR = MEDIA_DIR / "anim"
SCENE_CLASS = "GaussAnim"
RENDER_TIMEOUT_SECONDS = 240
FPS = 15
RESOLUTION = "854,480"
# 子进程 CPU 秒上限
CPU_LIMIT_SECONDS = RENDER_TIMEOUT_SECONDS + 60

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="anim-render")


class RenderError(Exception):
    """渲染失败，message 携带给模型看的报错尾段。"""


# 常见异常类名，用于从 manim 的装饰性报错框里抽出真正的错误行
_ERROR_LINE = re.compile(
    r"\b(FileNotFoundError|RuntimeError|NameError|SyntaxError|TypeError|"
    r"ValueError|AttributeError|IndexError|KeyError|ZeroDivisionError|"
    r"ModuleNotFoundError|IndentationError|MemoryError)\b.*"
)

# LaTeX 缺失的特殊提示：隐式 Tex（如 get_axis_labels 传字符串）静态
# 检查抓不到，只能靠渲染报错识别后给出可执行的修复方向
_LATEX_HINT = (
    "报错原因是环境缺少 LaTeX 可执行文件。除了直接写 Tex/MathTex，"
    "部分 API 传字符串也会内部调用它（Axes.get_axis_labels、"
    "LabeledDot、Angle 的 label 等）。请改传 Text 对象（带 "
    'font="Noto Sans CJK SC"）或干脆不用这些标签。'
)


def _error_summary(result: subprocess.CompletedProcess) -> str:
    """从 manim 的装饰性报错输出里抽可用信息，喂给修复模型。"""
    text = (result.stderr or "") + "\n" + (result.stdout or "")
    if "latex" in text:
        key_lines = [ln.strip() for ln in text.splitlines() if "latex" in ln.lower()]
        return _LATEX_HINT + "\n原始报错：" + (key_lines[-1] if key_lines else "FileNotFoundError: latex")[:300]
    lines = [ln.strip() for ln in text.splitlines() if _ERROR_LINE.search(ln)]
    if lines:
        # 取最后几个异常行，通常第一条就是根因所在帧
        return "\n".join(lines[-4:])[:800]
    return text[-600:].strip() or f"manim 退出码 {result.returncode}"


def _limit_resources() -> None:
    """子进程启动前的 CPU 上限（POSIX）。"""
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_LIMIT_SECONDS, CPU_LIMIT_SECONDS))


def _render_sync(code: str, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    workdir = Path(tempfile.mkdtemp(prefix="gauss-anim-"))
    try:
        (workdir / "scene.py").write_text(code, encoding="utf-8")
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
            raise RenderError(f"渲染超时（超过 {RENDER_TIMEOUT_SECONDS} 秒），请缩短动画时长") from exc
        if result.returncode != 0:
            raise RenderError(_error_summary(result))
        videos = sorted(media_dir.rglob(f"{SCENE_CLASS}.mp4"))
        if not videos:
            raise RenderError("渲染结束但没有产出视频文件")
        shutil.move(str(videos[0]), str(out_path))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def render(code: str, out_path: Path) -> None:
    """渲染动画代码为 mp4，在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _render_sync, code, out_path)

"""幻灯片保底渲染器：Manim 模板失败时的降级出片路径。

保底与主线共用同一份分镜与主音轨：每段按板书状态用 PIL 画一帧
（标题、板书行、强调框、右侧图形面板），按段表时长静止展示，
ffmpeg concat 合成画面后嵌音轨。分镜合法的前提下此路径必然出片，
是「永远出片」的最后一层；观感为静态幻灯片，不追求动画表现力。
函数图像的表达式解析与主线模板同规则（隐式乘法、Unicode 转换），
取值包安全壳防定义域外异常。
"""

from __future__ import annotations

import asyncio
import math
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.video.renderer import MUX_TIMEOUT_SECONDS, RenderError

WIDTH, HEIGHT = 854, 480
BG = (0, 0, 0)
TITLE_COLOR = (244, 197, 66)
TEXT_COLOR = (240, 240, 240)
HL_COLOR = (244, 197, 66)
PANEL_BORDER = (138, 143, 152)
GRAPH_COLOR = (77, 163, 255)
POINT_COLOR = (255, 107, 107)

# 图形面板区域（有 figure 的段，板书让出右侧）
PANEL_X0, PANEL_Y0, PANEL_X1, PANEL_Y1 = 544, 88, 830, 436

_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKSC-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
)

_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="slides-render")

_TRANSFORMS_CACHE: list | None = None


def _transforms():
    global _TRANSFORMS_CACHE
    if _TRANSFORMS_CACHE is None:
        from sympy.parsing.sympy_parser import (
            implicit_multiplication_application,
            standard_transformations,
        )

        _TRANSFORMS_CACHE = list(standard_transformations) + [
            implicit_multiplication_application
        ]
    return _TRANSFORMS_CACHE


def _load_font(size: int) -> ImageFont.FreeTypeFont:
    """中文字体：fontconfig 按名查找，退回常见路径，都没有报错。"""
    path = ""
    try:
        result = subprocess.run(
            ["fc-match", "-f", "%{file}", "Noto Sans CJK SC"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0 and result.stdout.strip():
            path = result.stdout.strip()
    except Exception:
        pass
    if not path or not Path(path).exists():
        path = next((c for c in _FONT_CANDIDATES if Path(c).exists()), "")
    if not path:
        raise RenderError("找不到中文字体（Noto Sans CJK SC），幻灯片渲染不可用")
    return ImageFont.truetype(path, size)


def _graph_fn(expr: str):
    """y=... 表达式转安全取值函数，规则与主线模板一致。"""
    from sympy import Symbol, lambdify
    from sympy.parsing.sympy_parser import parse_expr

    body = expr.split("=", 1)[1] if "=" in expr else expr
    body = body.replace("²", "**2").replace("³", "**3").replace("·", "*")
    # 模型偶发输出 ASCII 幂记号 x^2，sympy 把 ^ 当异或必然报错
    body = body.replace("^", "**")
    body = re.sub(r"√\s*\(", "sqrt(", body)
    body = re.sub(r"√\s*([0-9x.]+)", r"sqrt(\1)", body)
    raw = lambdify(Symbol("x"), parse_expr(body, transformations=_transforms()), modules=["math"])

    def safe(value: float) -> float:
        try:
            out = raw(value)
        except Exception:
            return math.nan
        if isinstance(out, bool) or not isinstance(out, (int, float)) or not math.isfinite(out):
            return math.nan
        return max(min(float(out), 20.0), -20.0)

    return safe


def _fit_font(draw: ImageDraw.ImageDraw, text: str, max_width: int, size: int, minimum: int = 14):
    """字号从 size 起步，超宽逐级缩小到 minimum。"""
    while size > minimum:
        font = _load_font(size)
        if draw.textlength(text, font=font) <= max_width:
            return font
        size -= 2
    return _load_font(minimum)


def _draw_figure(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    """右侧图形面板：函数图像或几何要素清单。"""
    draw.rectangle(
        (PANEL_X0, PANEL_Y0, PANEL_X1, PANEL_Y1), outline=PANEL_BORDER, width=2
    )
    if figure["kind"] == "graph":
        expr_font = _fit_font(draw, figure["expr"], PANEL_X1 - PANEL_X0 - 16, 16)
        draw.text((PANEL_X0 + 8, PANEL_Y0 + 8), figure["expr"], font=expr_font, fill=GRAPH_COLOR)
        # 数据范围 [-6,6]²，留出内边距
        pad = 24
        gx0, gy0, gx1, gy1 = PANEL_X0 + pad, PANEL_Y0 + 36, PANEL_X1 - pad, PANEL_Y1 - pad

        def to_px(x: float, y: float) -> tuple[float, float]:
            px = gx0 + (x + 6) / 12 * (gx1 - gx0)
            py = gy1 - (y + 6) / 12 * (gy1 - gy0)
            return px, py

        # 坐标轴（数据原点过零线）
        ox, oy = to_px(0, 0)
        draw.line((gx0, oy, gx1, oy), fill=PANEL_BORDER, width=1)
        draw.line((ox, gy0, ox, gy1), fill=PANEL_BORDER, width=1)
        fn = _graph_fn(figure["expr"])
        samples = 200
        previous: tuple[float, float] | None = None
        for index in range(samples + 1):
            x = -6 + 12 * index / samples
            y = fn(x)
            point = to_px(x, y) if not math.isnan(y) else None
            if previous and point and abs(point[1] - previous[1]) < (gy1 - gy0):
                draw.line((*previous, *point), fill=GRAPH_COLOR, width=2)
            previous = point
        for point in figure.get("points", []):
            px, py = to_px(point["x"], point["y"])
            draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=POINT_COLOR)
            label = point.get("label", "")
            if label:
                draw.text((px + 5, py - 14), label, font=_load_font(14), fill=POINT_COLOR)
        return
    # shapes：要素清单
    font = _load_font(18)
    y = PANEL_Y0 + 18
    for item in figure["items"][:6]:
        item_font = _fit_font(draw, item, PANEL_X1 - PANEL_X0 - 24, 18)
        draw.text((PANEL_X0 + 12, y), item, font=item_font, fill=TEXT_COLOR)
        y += 32


def _draw_frame(scene: dict, title: str, has_figure: bool) -> Image.Image:
    """一段板书帧：标题带、板书行（含强调框）、右侧图形面板。"""
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    title_font = _fit_font(draw, title, WIDTH - 80, 30)
    title_width = draw.textlength(title, font=title_font)
    draw.text(((WIDTH - title_width) / 2, 14), title, font=title_font, fill=TITLE_COLOR)

    text_right = PANEL_X0 - 24 if has_figure else WIDTH - 32
    y = 84
    line_height = 44
    for row, line in enumerate(scene["lines"][:8], 1):
        font = _fit_font(draw, line, text_right - 32, 24)
        draw.text((32, y), line, font=font, fill=TEXT_COLOR)
        if row in scene["highlight"]:
            width = draw.textlength(line, font=font)
            draw.rectangle(
                (26, y - 4, 38 + width, y + line_height - 8), outline=HL_COLOR, width=2
            )
        y += line_height
    if has_figure and scene["figure"]:
        _draw_figure(draw, scene["figure"])
    return image


def _render_sync(storyboard: dict, scene_times: list[dict], track_path: Path, out_path: Path) -> None:
    task_dir = out_path.parent
    task_dir.mkdir(parents=True, exist_ok=True)
    figure_seen = False
    for scene, timing in zip(storyboard["scenes"], scene_times):
        if scene["figure"]:
            figure_seen = True
        frame = _draw_frame(scene, storyboard["title"], figure_seen)
        frame.save(task_dir / f"frame-{timing['index']}.png")

    # concat 清单：每帧带时长，末帧重复一次（concat demuxer 的约定）
    lines = ["ffconcat version 1.0"]
    for timing in scene_times:
        lines.append(f"file 'frame-{timing['index']}.png'")
        lines.append(f"duration {timing['duration']}")
    lines.append(f"file 'frame-{scene_times[-1]['index']}.png'")
    (task_dir / "frames.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    command = [
        "ffmpeg",
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        "frames.txt",
        "-i",
        track_path.name,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-r",
        "15",
        "-c:a",
        "aac",
        "-b:a",
        "160k",
        "-shortest",
        out_path.name,
    ]
    try:
        result = subprocess.run(
            command, cwd=task_dir, capture_output=True, text=True, timeout=MUX_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as exc:
        raise RenderError(f"幻灯片合成超时（超过 {MUX_TIMEOUT_SECONDS} 秒）") from exc
    if result.returncode != 0:
        raise RenderError(f"幻灯片合成失败：{(result.stderr or '')[-400:]}")
    for frame in task_dir.glob("frame-*.png"):
        frame.unlink(missing_ok=True)
    (task_dir / "frames.txt").unlink(missing_ok=True)


async def render_slides(
    storyboard: dict, scene_times: list[dict], track_path: Path, out_path: Path
) -> None:
    """按分镜逐段出帧并合成为带语音的幻灯片视频，在专用线程上执行。"""
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(_EXECUTOR, _render_sync, storyboard, scene_times, track_path, out_path)

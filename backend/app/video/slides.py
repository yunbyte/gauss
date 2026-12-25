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
PALETTE = [(77, 163, 255), (255, 107, 107), (82, 196, 26), (244, 197, 66)]
TEXT_DIM = (170, 176, 186)

# 图形面板区域（有 figure 的段，板书让位：图形在左、板书写在右）
PANEL_X0, PANEL_Y0, PANEL_X1, PANEL_Y1 = 24, 88, 310, 436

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
    """右侧图形面板：五种图型或几何要素清单。"""
    draw.rectangle(
        (PANEL_X0, PANEL_Y0, PANEL_X1, PANEL_Y1), outline=PANEL_BORDER, width=2
    )
    kind = figure["kind"]
    if kind == "graph":
        _draw_graph(draw, figure)
    elif kind == "numberline":
        _draw_numberline(draw, figure)
    elif kind == "bar":
        _draw_bar(draw, figure)
    elif kind == "line":
        _draw_line_chart(draw, figure)
    elif kind == "pie":
        _draw_pie(draw, figure)
    elif kind == "geometry":
        _draw_geometry(draw, figure)
    else:
        _draw_shapes(draw, figure)


def _draw_graph(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    curves = figure.get("curves") or [{"expr": figure.get("expr", "")}]
    low, high = figure.get("range") or [-6, 6]
    first_expr = curves[0].get("expr", "")
    expr_font = _fit_font(draw, first_expr, PANEL_X1 - PANEL_X0 - 16, 16)
    draw.text((PANEL_X0 + 8, PANEL_Y0 + 8), first_expr, font=expr_font, fill=GRAPH_COLOR)
    pad = 24
    gx0, gy0, gx1, gy1 = PANEL_X0 + pad, PANEL_Y0 + 36, PANEL_X1 - pad, PANEL_Y1 - pad

    def to_px(x: float, y: float) -> tuple[float, float]:
        px = gx0 + (x - low) / (high - low) * (gx1 - gx0)
        py = gy1 - (y + 6) / 12 * (gy1 - gy0)
        return px, py

    ox, oy = to_px(0, 0)
    draw.line((gx0, oy, gx1, oy), fill=PANEL_BORDER, width=1)
    draw.line((ox, gy0, ox, gy1), fill=PANEL_BORDER, width=1)
    # 刻度数字：学生才能读出点的坐标（原点不标，避开两轴交叉）
    tick_font = _load_font(11)
    step = 2 if high - low >= 8 else 1
    tick = math.ceil(low / step) * step
    while tick <= high:
        if tick != 0:
            tx, _ = to_px(tick, 0)
            label = str(tick)
            draw.text((tx - draw.textlength(label, font=tick_font) / 2, oy + 4), label,
                      font=tick_font, fill=TEXT_DIM)
        tick += step
    for value in range(-6, 7, 2):
        if value != 0:
            _, ty = to_px(0, value)
            draw.text((ox + 4, ty - 6), str(value), font=tick_font, fill=TEXT_DIM)
    for index, curve in enumerate(curves):
        color = PALETTE[index % len(PALETTE)]
        try:
            fn = _graph_fn(curve["expr"])
        except Exception:
            continue
        samples = 200
        previous: tuple[float, float] | None = None
        for sample in range(samples + 1):
            x = low + (high - low) * sample / samples
            y = fn(x)
            point = to_px(x, y) if not math.isnan(y) else None
            if previous and point and abs(point[1] - previous[1]) < (gy1 - gy0):
                draw.line((*previous, *point), fill=color, width=2)
            previous = point
    for point in figure.get("points", []):
        px, py = to_px(point["x"], point["y"])
        draw.ellipse((px - 3, py - 3, px + 3, py + 3), fill=POINT_COLOR)
        label = point.get("label", "")
        if label:
            draw.text((px + 5, py - 14), label, font=_load_font(14), fill=POINT_COLOR)


def _axis_extent(intervals: list[dict]) -> tuple[float, float]:
    """数轴范围：数据外扩 1，至少覆盖 -5~5。"""
    numbers = []
    for interval in intervals:
        for key in ("from", "to"):
            value = interval.get(key)
            if isinstance(value, (int, float)):
                numbers.append(value)
    low = min(numbers + [-5]) - 1
    high = max(numbers + [5]) + 1
    return low, high


def _draw_numberline(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    intervals = figure.get("intervals", [])
    if not intervals:
        return
    low, high = _axis_extent(intervals)
    axis_y = (PANEL_Y0 + PANEL_Y1) // 2 + 10
    x0, x1 = PANEL_X0 + 20, PANEL_X1 - 20

    def px(x: float) -> float:
        return x0 + (x - low) / (high - low) * (x1 - x0)

    draw.line((x0, axis_y, x1, axis_y), fill=PANEL_BORDER, width=2)
    step = 2 if high - low > 12 else 1
    tick = math.ceil(low)
    tick_font = _load_font(13)
    while tick <= high:
        tx = px(tick)
        draw.line((tx, axis_y - 4, tx, axis_y + 4), fill=PANEL_BORDER, width=1)
        draw.text((tx - 4, axis_y + 8), str(tick), font=tick_font, fill=TEXT_DIM)
        tick += step
    color = PALETTE[0]
    dot_r = 4
    for index, interval in enumerate(intervals):
        neg_inf = interval["from"] == "-∞"
        pos_inf = interval["to"] == "∞"
        start = x0 + 2 if neg_inf else px(interval["from"])
        end = x1 - 2 if pos_inf else px(interval["to"])
        draw.line((start, axis_y, end, axis_y), fill=color, width=6)
        if neg_inf:
            draw.polygon([(start, axis_y), (start + 8, axis_y - 5), (start + 8, axis_y + 5)], fill=color)
        elif interval.get("from_open", True):
            draw.ellipse((start - dot_r, axis_y - dot_r, start + dot_r, axis_y + dot_r), outline=color, width=2)
        else:
            draw.ellipse((start - dot_r, axis_y - dot_r, start + dot_r, axis_y + dot_r), fill=color)
        if pos_inf:
            draw.polygon([(end, axis_y), (end - 8, axis_y - 5), (end - 8, axis_y + 5)], fill=color)
        elif interval.get("to_open", True):
            draw.ellipse((end - dot_r, axis_y - dot_r, end + dot_r, axis_y + dot_r), outline=color, width=2)
        else:
            draw.ellipse((end - dot_r, axis_y - dot_r, end + dot_r, axis_y + dot_r), fill=color)
    label = figure.get("label")
    if label:
        draw.text((PANEL_X0 + 12, PANEL_Y0 + 10), label, font=_load_font(15), fill=color)


def _chart_frame() -> tuple[int, int, int, int]:
    return PANEL_X0 + 26, PANEL_X1 - 12, PANEL_Y0 + 30, PANEL_Y1 - 26


def _draw_bar(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    categories = figure.get("categories", [])
    values = figure.get("values", [])
    if not categories or not values:
        return
    x0, x1, y0, y1 = _chart_frame()
    vmax = max(max(values), 1)
    slot = (x1 - x0) / len(categories)
    bar_w = min(slot * 0.62, 44)
    value_font = _load_font(14)
    draw.line((x0, y1, x1, y1), fill=PANEL_BORDER, width=2)
    for index, value in enumerate(values):
        height = max(value / vmax * (y1 - y0), 2)
        cx = x0 + slot * (index + 0.5)
        draw.rectangle((cx - bar_w / 2, y1 - height, cx + bar_w / 2, y1), fill=PALETTE[0])
        label = str(int(value)) if float(value).is_integer() else str(value)
        draw.text((cx - 6, y1 - height - 18), label, font=value_font, fill=TEXT_COLOR)
        category_font = _fit_font(draw, categories[index], slot - 2, 13)
        draw.text((cx - draw.textlength(categories[index], font=category_font) / 2, y1 + 4),
                  categories[index], font=category_font, fill=TEXT_DIM)
    ylabel = figure.get("ylabel")
    if ylabel:
        draw.text((PANEL_X0 + 12, PANEL_Y0 + 8), ylabel, font=_load_font(13), fill=TEXT_DIM)


def _draw_line_chart(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    xlabels = figure.get("xlabels", [])
    series = figure.get("series", [])
    if not xlabels or not series:
        return
    x0, x1, y0, y1 = _chart_frame()
    vmax = max(max(v for s in series for v in s.get("values", [1])), 1)
    slot = (x1 - x0 - 16) / max(len(xlabels) - 1, 1)

    def px(i: int) -> float:
        return x0 + 8 + slot * i

    def py(v: float) -> float:
        return y1 - v / vmax * (y1 - y0 - 8) - 4

    draw.line((x0, y0, x0, y1), fill=PANEL_BORDER, width=2)
    draw.line((x0, y1, x1, y1), fill=PANEL_BORDER, width=2)
    label_font = _fit_font(draw, xlabels[0], slot + 6, 12)
    for i, label in enumerate(xlabels):
        draw.text((px(i) - 8, y1 + 4), label, font=label_font, fill=TEXT_DIM)
    for sindex, s in enumerate(series):
        color = PALETTE[sindex % len(PALETTE)]
        points = [(px(i), py(v)) for i, v in enumerate(s.get("values", []))]
        for a, b in zip(points, points[1:]):
            draw.line((*a, *b), fill=color, width=2)
        for a in points:
            draw.ellipse((a[0] - 2.5, a[1] - 2.5, a[0] + 2.5, a[1] + 2.5), fill=color)
        if s.get("name"):
            draw.text((x1 - 60, y0 + sindex * 16), s["name"], font=_load_font(13), fill=color)


def _draw_pie(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    labels = figure.get("labels", [])
    values = figure.get("values", [])
    total = sum(values)
    if total <= 0:
        return
    cx = PANEL_X0 + 100
    cy = (PANEL_Y0 + PANEL_Y1) // 2
    radius = 92
    start = -90.0
    for index, value in enumerate(values):
        sweep = value / total * 360
        color = PALETTE[index % len(PALETTE)]
        draw.pieslice((cx - radius, cy - radius, cx + radius, cy + radius), start, start + sweep, fill=color)
        if sweep / 360 > 0.05:
            import math as _math

            mid = _math.radians(start + sweep / 2)
            px = cx + (radius + 14) * _math.cos(mid)
            py = cy + (radius + 14) * _math.sin(mid)
            percent = round(value / total * 100)
            draw.text((px - 8, py - 8), f"{percent}%", font=_load_font(13), fill=TEXT_COLOR)
        start += sweep
    ly = PANEL_Y0 + 22
    for index, label in enumerate(labels):
        color = PALETTE[index % len(PALETTE)]
        draw.rectangle((PANEL_X0 + 200, ly, PANEL_X0 + 212, ly + 12), fill=color)
        draw.text((PANEL_X0 + 218, ly - 1), label, font=_load_font(14), fill=TEXT_COLOR)
        ly += 22


def _draw_geometry(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    """真几何图形（PIL）：点、连线、辅助虚线、角弧、直角标、等长刻度。"""
    raw_points = figure.get("points") or {}
    names = list(raw_points.keys())
    if len(names) < 3:
        return
    pts = {name: (float(v[0]), float(v[1])) for name, v in raw_points.items()}
    xs = [p[0] for p in pts.values()]
    ys = [p[1] for p in pts.values()]
    circle_info = figure.get("circle") or {}
    if circle_info and str(circle_info.get("center")) in pts:
        cc = pts[str(circle_info["center"])]
        radius = float(circle_info.get("r") or 0)
        xs += [cc[0] - radius, cc[0] + radius]
        ys += [cc[1] - radius, cc[1] + radius]
    pad = 18
    gx0, gx1 = PANEL_X0 + pad, PANEL_X1 - pad
    gy0, gy1 = PANEL_Y0 + pad, PANEL_Y1 - pad
    scale = min((gx1 - gx0) / max(max(xs) - min(xs), 0.001),
                (gy1 - gy0) / max(max(ys) - min(ys), 0.001))
    midx, midy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    center_x, center_y = (gx0 + gx1) / 2, (gy0 + gy1) / 2

    def pt(name):
        x, y = pts[name]
        return (center_x + (x - midx) * scale, center_y - (y - midy) * scale)

    def dashed(p1, p2, color):
        import math as _math

        length = _math.hypot(p2[0] - p1[0], p2[1] - p1[1])
        ux = (p2[0] - p1[0]) / (length or 1)
        uy = (p2[1] - p1[1]) / (length or 1)
        position = 0.0
        while position < length:
            end = min(position + 7, length)
            draw.line((p1[0] + ux * position, p1[1] + uy * position,
                       p1[0] + ux * end, p1[1] + uy * end), fill=TEXT_DIM, width=2)
            position = end + 5

    circle_info = figure.get("circle") or {}
    if circle_info:
        ccx, ccy = pt(circle_info["center"])
        radius = float(circle_info["r"]) * scale
        draw.ellipse((ccx - radius, ccy - radius, ccx + radius, ccy + radius),
                     outline=TEXT_COLOR, width=2)
    for pair in figure.get("segments") or []:
        p1, p2 = pt(pair[0]), pt(pair[1])
        draw.line((*p1, *p2), fill=TEXT_COLOR, width=2)
    for pair in figure.get("aux") or []:
        dashed(pt(pair[0]), pt(pair[1]), TEXT_DIM)

    centroid_x = sum(p[0] for p in pts.values()) / len(pts)
    centroid_y = sum(p[1] for p in pts.values()) / len(pts)
    name_font = _load_font(15)
    for name, point in pts.items():
        px, py = pt(name)
        draw.ellipse((px - 2.5, py - 2.5, px + 2.5, py + 2.5), fill=TEXT_COLOR)
        dx, dy = px - centroid_x, py - centroid_y
        norm = math.hypot(dx, dy) or 1.0
        draw.text((px + dx / norm * 12 - 4, py + dy / norm * 12 - 8), name,
                  font=name_font, fill=TEXT_COLOR)

    import math as _math

    for item in figure.get("angles") or []:
        vertex, arm1, arm2 = pt(item["at"]), pt(item["to1"]), pt(item["to2"])
        a1 = _math.atan2(arm1[1] - vertex[1], arm1[0] - vertex[0])
        a2 = _math.atan2(arm2[1] - vertex[1], arm2[0] - vertex[0])
        sweep = a2 - a1
        while sweep > _math.pi:
            sweep -= 2 * _math.pi
        while sweep < -_math.pi:
            sweep += 2 * _math.pi
        radius = 24
        samples = 24
        previous = None
        for i in range(samples + 1):
            angle = a1 + sweep * i / samples
            point = (vertex[0] + radius * _math.cos(angle), vertex[1] + radius * _math.sin(angle))
            if previous:
                draw.line((*previous, *point), fill=HL_COLOR, width=2)
            previous = point
        text_value = item.get("text")
        if text_value:
            mid = a1 + sweep / 2
            draw.text((vertex[0] + (radius + 14) * _math.cos(mid) - 8,
                       vertex[1] + (radius + 14) * _math.sin(mid) - 8),
                      text_value, font=_load_font(14), fill=HL_COLOR)

    for item in figure.get("rights") or []:
        vertex, arm1, arm2 = pt(item["at"]), pt(item["to1"]), pt(item["to2"])
        size = 11
        u1 = ((arm1[0] - vertex[0]), (arm1[1] - vertex[1]))
        u2 = ((arm2[0] - vertex[0]), (arm2[1] - vertex[1]))
        n1 = _math.hypot(*u1) or 1
        n2 = _math.hypot(*u2) or 1
        d1 = (u1[0] / n1 * size, u1[1] / n1 * size)
        d2 = (u2[0] / n2 * size, u2[1] / n2 * size)
        c1 = (vertex[0] + d1[0], vertex[1] + d1[1])
        c2 = (vertex[0] + d1[0] + d2[0], vertex[1] + d1[1] + d2[1])
        c3 = (vertex[0] + d2[0], vertex[1] + d2[1])
        draw.line((*c1, *c2), fill=HL_COLOR, width=2)
        draw.line((*c2, *c3), fill=HL_COLOR, width=2)

    for group in figure.get("equals") or []:
        for pair in group:
            p1, p2 = pt(pair[0]), pt(pair[1])
            mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
            length = _math.hypot(p2[0] - p1[0], p2[1] - p1[1]) or 1
            ux = (p2[0] - p1[0]) / length
            uy = (p2[1] - p1[1]) / length
            draw.line((mx - uy * 5, my + ux * 5, mx + uy * 5, my - ux * 5), fill=(82, 196, 26), width=2)


def _draw_shapes(draw: ImageDraw.ImageDraw, figure: dict) -> None:
    font = _load_font(18)
    y = PANEL_Y0 + 18
    for item in figure["items"][:6]:
        item_font = _fit_font(draw, item, PANEL_X1 - PANEL_X0 - 24, 18)
        draw.text((PANEL_X0 + 12, y), item, font=item_font, fill=TEXT_COLOR)
        y += 32


def _draw_frame(scene: dict, title: str, has_figure: bool) -> Image.Image:
    """一段板书帧：标题带、图形面板（左）、板书行（含强调框，右）。"""
    image = Image.new("RGB", (WIDTH, HEIGHT), BG)
    draw = ImageDraw.Draw(image)
    title_font = _fit_font(draw, title, WIDTH - 80, 30)
    title_width = draw.textlength(title, font=title_font)
    draw.text(((WIDTH - title_width) / 2, 14), title, font=title_font, fill=TITLE_COLOR)

    text_x = PANEL_X1 + 24 if has_figure else 32
    text_right = WIDTH - 32
    y = 84
    line_height = 44
    for row, line in enumerate(scene["lines"][:8], 1):
        font = _fit_font(draw, line, text_right - text_x, 24)
        draw.text((text_x, y), line, font=font, fill=TEXT_COLOR)
        if row in scene["highlight"]:
            width = draw.textlength(line, font=font)
            draw.rectangle(
                (text_x - 6, y - 4, text_x + 12 + width, y + line_height - 8),
                outline=HL_COLOR,
                width=2,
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

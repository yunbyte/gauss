"""讲题视频的 Manim 模板场景：分镜数据 + 固定模板代码合成场景文件。

模板是本模块内置的常量代码，分镜 JSON 以字面量注入 DATA；场景按
段推进，每段时长取自音频时钟的段表。板书是全量状态，段间做差量
过渡（新增行淡入、消失行淡出、保留行平移归位），一切动画的
run_time 都从本段预算扣减、剩余定格等待——画面长度因此跟随音频。

图形与板书同一哲学：figure 也是全量状态，模板按元素键做差量——
新元素按类型入场（曲线描画、柱子自底生长、点浮现），消失元素淡出，
保留元素原位不动，图形因此随讲解步骤逐步生长。支持五种图形：
graph 函数图像（多曲线）、numberline 数轴解集、bar 条形、line 折线、
pie 扇形，shapes 文字要素清单不变。

函数图像经 sympy 解析表达式（隐式乘法、Unicode 上标），取值包
安全壳防定义域外异常拖垮整片渲染。
"""

from __future__ import annotations

SCENE_CLASS = "GaussVideo"

# 有图形时板书让出左侧：图形面板在窗口左边固定位置，板书写在右边
# （用户拍板的版式）。板书带的左边界与宽度在模板的 _board_pass 里
_PANEL_CENTER_X = -4.2

_TEMPLATE = '''from manim import *

import math
import re

import numpy as np
import sympy as sp
from sympy.parsing.sympy_parser import (
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
)

FONT = "Noto Sans CJK SC"
HL_COLOR = "#f4c542"
PALETTE = ["#4da3ff", "#ff6b6b", "#52c41a", "#f4c542"]
POINT_RED = "#ff6b6b"
INK = "#e8e8e8"
GRID_COLOR = "#5a6070"
LINE_LEFT_X = -6.5
LINE_START_Y = 2.35
LINE_STEP = 0.55
LINE_MAX = 8
BOARD_LEFT_X = 0.4
BOARD_WIDTH = 6.1

_TRANSFORMS = standard_transformations + (implicit_multiplication_application,)


def make_text(source, width_limit, font_size=26):
    """一行板书文本，超宽等比缩小，不足宽度不放大。"""
    text = Text(source, font=FONT, font_size=font_size)
    if text.width > width_limit:
        text.scale_to_fit_width(width_limit)
    return text


def parse_graph_fn(expr):
    """y=... 表达式转可调用函数。

    隐式乘法交给 sympy 的解析变换；Unicode 记号先转 Python 写法。
    取值包安全壳：定义域外、除零、非有限值一律钳到边界，曲线画成
    近似竖直段也不让异常冒出拖垮整片渲染。
    """
    body = expr.split("=", 1)[1] if "=" in expr else expr
    body = body.replace("²", "**2").replace("³", "**3").replace("·", "*")
    # 模型偶发输出 ASCII 幂记号 x^2，sympy 把 ^ 当异或必然报错
    body = body.replace("^", "**")
    body = re.sub(r"√\\s*\\(", "sqrt(", body)
    body = re.sub(r"√\\s*([0-9x.]+)", r"sqrt(\\1)", body)
    raw = parse_expr(body, transformations=_TRANSFORMS)
    fn = sp.lambdify(sp.Symbol("x"), raw, modules=["math"])

    def safe(value):
        try:
            out = fn(value)
        except Exception:
            return 20.0
        if isinstance(out, bool) or not isinstance(out, (int, float)) or not math.isfinite(out):
            return 20.0
        return max(min(float(out), 20.0), -20.0)

    return safe


def _tick_step(span):
    """坐标轴刻度步长：随范围取 1/2/4/5，保持画面上 4~10 个刻度。"""
    for step in (1, 2, 4, 5, 10):
        if span / step <= 10:
            return step
    return 10


def _build_graph(fig):
    """函数图像面板：坐标系 + 多曲线 + 关键点，元素键供差量动画。

    曲线按坐标轴的 y 范围裁剪（超出的采样点丢弃、分段连线），不会
    溢出画面。y 范围按曲线走势与关键点自动适配（顶点必须可见）；
    轴线两端超出最外侧刻度一小段并加小箭头，表达「无限延伸」，
    不在整格处生硬截断。
    """
    low, high = fig.get("range") or [-8, 8]
    step = _tick_step(high - low)

    # 先采样曲线，为 y 范围适配收集数据：超出 ±10 的极端值不参与
    # 范围计算（否则抛物线两端会把视野拉到几十格高），只保留有限值。
    # 解析失败的曲线记 None，保持与 curves 的下标对齐
    count = 240
    sampled: list[tuple[float, float]] = []
    parsed_fns: list = []
    for curve in fig.get("curves", []):
        try:
            parsed_fns.append(parse_graph_fn(curve.get("expr", "")))
        except Exception:
            parsed_fns.append(None)
    for fn in parsed_fns:
        if fn is None:
            continue
        for i in range(count + 1):
            x = (low + 0.12) + (high - low - 0.24) * i / count
            y = fn(x)
            if math.isfinite(y) and abs(y) <= 10.0:
                sampled.append((x, y))

    key_ys = [
        float(point["y"])
        for point in fig.get("points", [])
        if isinstance(point.get("y"), (int, float))
    ]
    sampled_ys = [y for _, y in sampled]
    pool = sampled_ys + key_ys
    if pool:
        pad = 0.8
        y_bottom = max(min(pool) - pad, -14.0)
        y_top = min(max(pool) + pad, 14.0)
        if 0.0 < y_bottom or 0.0 > y_top:
            # 原点要可见：把 0 纳入视野
            y_bottom = min(y_bottom, -pad)
            y_top = max(y_top, pad)
    else:
        y_bottom, y_top = -6.0, 6.0
    if y_top - y_bottom < 4.0:
        mid = (y_top + y_bottom) / 2
        y_bottom, y_top = mid - 2.0, mid + 2.0
    ystep = _tick_step(y_top - y_bottom)

    ax = Axes(
        x_range=[low, high, step],
        y_range=[y_bottom, y_top, ystep],
        x_length=4.6,
        y_length=4.2,
        axis_config={{"stroke_width": 2, "include_ticks": True, "tick_size": 0.08, "include_tip": False}},
    ).move_to([-4.2, -0.9, 0])
    elements = {{"axes": (VGroup(ax), Create)}}
    # 刻度数字用 Text 手写（include_numbers 走 TeX，渲染机没有 LaTeX）；
    # 原点 0 不标，避免两轴交叉处重叠
    numbers = []
    tick = math.ceil(low / step) * step
    while tick <= high:
        if tick != 0:
            numbers.append(
                Text(str(tick), font=FONT, font_size=16, color=INK)
                .move_to(ax.c2p(tick, 0) + [0, -0.3, 0])
            )
        tick += step
    ytick = math.ceil(y_bottom / ystep) * ystep
    while ytick <= y_top:
        if ytick != 0:
            numbers.append(
                Text(str(ytick), font=FONT, font_size=16, color=INK)
                .move_to(ax.c2p(0, ytick) + [0.36, 0, 0])
            )
        ytick += ystep
    if numbers:
        elements["axes_numbers"] = (VGroup(*numbers), FadeIn)
    # 轴线两端超出最外侧刻度一小段，表达「无限延伸」；小箭头只加在
    # x 轴右端与 y 轴上端（正方向惯例），左端与下端的延伸不带箭头
    extensions = []
    ext = 0.45 * step
    extensions.append(
        Line(ax.c2p(low, 0), ax.c2p(low - ext, 0), stroke_width=2, color=INK)
    )
    extensions.append(
        Arrow(ax.c2p(high, 0), ax.c2p(high + ext, 0), buff=0, stroke_width=2, tip_length=0.14, color=INK)
    )
    ext_y = 0.45 * ystep
    extensions.append(
        Line(ax.c2p(0, y_bottom), ax.c2p(0, y_bottom - ext_y), stroke_width=2, color=INK)
    )
    extensions.append(
        Arrow(ax.c2p(0, y_top), ax.c2p(0, y_top + ext_y), buff=0, stroke_width=2, tip_length=0.14, color=INK)
    )
    elements["axis_tips"] = (VGroup(*extensions), FadeIn)
    for index, curve in enumerate(fig.get("curves", [])):
        color = PALETTE[index % len(PALETTE)]
        fn = parsed_fns[index] if index < len(parsed_fns) else None
        if fn is None:
            continue
        # 采样并按 y 轴范围裁剪：超出范围的点丢弃、断开成分段，
        # 曲线始终在坐标系内（大数值函数的两端不会溢出画面）
        runs: list[list] = []
        current: list = []
        for i in range(count + 1):
            x = (low + 0.12) + (high - low - 0.24) * i / count
            y = fn(x)
            if not math.isfinite(y) or y > y_top or y < y_bottom:
                if len(current) >= 2:
                    runs.append(current)
                current = []
                continue
            current.append(ax.c2p(x, y))
        if len(current) >= 2:
            runs.append(current)
        if not any(len(run) >= 2 for run in runs):
            continue
        plot = VGroup()
        for run in runs:
            path = VMobject(stroke_color=color, stroke_width=3)
            path.set_points_as_corners(run)
            plot.add(path)
        label = Text(curve["expr"], font=FONT, font_size=16, color=color)
        label.move_to([-4.2, 1.35 - index * 0.34, 0])
        elements[f"curve:{{index}}"] = (VGroup(plot, label), Create)
    drawn_spots: list[tuple[float, float]] = []
    for index, point in enumerate(fig.get("points", [])):
        try:
            spot = ax.c2p(point["x"], point["y"])
        except Exception:
            continue
        # 同位置只画一次（如顶点恰为切点时两个关键点重合，标签会叠字）
        if any(abs(spot[0] - d[0]) < 0.01 and abs(spot[1] - d[1]) < 0.01 for d in drawn_spots):
            continue
        drawn_spots.append((spot[0], spot[1]))
        dot = Dot(spot, color=POINT_RED, radius=0.07)
        tag = Text(point.get("label", ""), font=FONT, font_size=16, color=POINT_RED)
        tag.next_to(dot, UR, buff=0.06)
        elements[f"point:{{index}}"] = (VGroup(dot, tag), FadeIn)
    return elements


def _build_numberline(fig):
    """数轴解集面板：轴线刻度 + 区间粗线与开闭端点。"""
    centers = []
    for interval in fig.get("intervals", []):
        if isinstance(interval["from"], (int, float)):
            centers.append(interval["from"])
        if isinstance(interval["to"], (int, float)):
            centers.append(interval["to"])
    low, high = (min(centers) - 1, max(centers) + 1) if centers else (-5, 5)
    low, high = min(low, -5), max(high, 5)
    y0 = -0.4
    x0, x1 = -6.2, -2.2

    def px(x):
        return x0 + (x - low) / (high - low) * (x1 - x0)

    axis = Line([x0, y0, 0], [x1, y0, 0], color=GRID_COLOR, stroke_width=2)
    parts = [axis]
    step = _tick_step(high - low)
    number = math.ceil(low)
    while number <= high:
        tick_x = px(number)
        parts.append(Line([tick_x, y0 - 0.07, 0], [tick_x, y0 + 0.07, 0], color=GRID_COLOR, stroke_width=1.5))
        parts.append(Text(str(number), font=FONT, font_size=14, color=INK).move_to([tick_x, y0 - 0.3, 0]))
        number += step
    elements = {{"nl_axis": (VGroup(*parts), Create)}}
    color = PALETTE[0]
    for index, interval in enumerate(fig.get("intervals", [])):
        neg_inf = interval["from"] == "-∞"
        pos_inf = interval["to"] == "∞"
        start = x0 + 0.05 if neg_inf else px(interval["from"])
        end = x1 - 0.05 if pos_inf else px(interval["to"])
        group = VGroup(Line([start, y0, 0], [end, y0, 0], color=color, stroke_width=7))
        if not neg_inf:
            if interval.get("from_open", True):
                group.add(Circle(radius=0.055, color=color, stroke_width=2.5, fill_color="#000", fill_opacity=1).move_to([start, y0, 0]))
            else:
                group.add(Dot([start, y0, 0], radius=0.055, color=color))
        if not pos_inf:
            if interval.get("to_open", True):
                group.add(Circle(radius=0.055, color=color, stroke_width=2.5, fill_color="#000", fill_opacity=1).move_to([end, y0, 0]))
            else:
                group.add(Dot([end, y0, 0], radius=0.055, color=color))
        elements[f"nl_interval:{{index}}"] = (group, FadeIn)
    if fig.get("label"):
        tag = Text(fig["label"], font=FONT, font_size=18, color=color)
        tag.move_to([-4.2, 0.6, 0])
        elements["nl_label"] = (tag, FadeIn)
    return elements


def _chart_frame():
    """统计图面板的绘图区范围。"""
    return -6.2, -2.2, -2.2, 1.6  # x0, x1, y_bottom, y_top


def _build_bar(fig):
    """条形图面板：柱子自底生长，数值在柱顶、类别在轴下。"""
    x0, x1, y0, y1 = _chart_frame()
    baseline = Line([x0, y0, 0], [x1, y0, 0], color=GRID_COLOR, stroke_width=2)
    elements = {{"bar_base": (baseline, Create)}}
    categories = fig.get("categories", [])
    values = fig.get("values", [])
    if not categories or not values:
        return elements
    vmax = max(max(values), 1)
    slot = (x1 - x0) / len(categories)
    bar_w = min(slot * 0.6, 0.7)
    for index, value in enumerate(values):
        height = max(value / vmax * (y1 - y0), 0.03)
        cx = x0 + slot * (index + 0.5)
        rect = Rectangle(width=bar_w, height=height, fill_color=PALETTE[0], fill_opacity=0.85, stroke_width=0)
        rect.move_to([cx, y0 + height / 2, 0])
        value_tag = Text(str(int(value)) if float(value).is_integer() else str(value), font=FONT, font_size=15, color=INK)
        value_tag.move_to([cx, y0 + height + 0.16, 0])
        category_tag = make_text(categories[index], slot - 0.05, font_size=15)
        category_tag.move_to([cx, y0 - 0.28, 0])
        elements[f"bar:{{index}}"] = (VGroup(rect, value_tag, category_tag), FadeIn)
    if fig.get("ylabel"):
        tag = Text(fig["ylabel"], font=FONT, font_size=15, color=INK)
        tag.move_to([x0 - 0.1, y1 + 0.15, 0])
        elements["bar_ylabel"] = (tag, FadeIn)
    return elements


def _build_line_chart(fig):
    """折线图面板：折线描画 + 数据点，序列名做图例。"""
    x0, x1, y0, y1 = _chart_frame()
    xlabels = fig.get("xlabels", [])
    parts = [
        Line([x0, y0, 0], [x0, y1, 0], color=GRID_COLOR, stroke_width=2),
        Line([x0, y0, 0], [x1, y0, 0], color=GRID_COLOR, stroke_width=2),
    ]
    vmax = 1
    for series in fig.get("series", []):
        for value in series.get("values", []):
            vmax = max(vmax, value)
    elements = {{"line_axes": (VGroup(*parts), Create)}}
    slot = (x1 - x0 - 0.3) / max(len(xlabels) - 1, 1)
    for index, label in enumerate(xlabels):
        tag = make_text(label, slot + 0.25, font_size=15)
        tag.move_to([x0 + 0.15 + slot * index, y0 - 0.28, 0])
        elements[f"line_xlabel:{{index}}"] = (tag, FadeIn)
    for sindex, series in enumerate(fig.get("series", [])):
        color = PALETTE[sindex % len(PALETTE)]
        corners = [
            [x0 + 0.15 + slot * i, y0 + v / vmax * (y1 - y0 - 0.2) + 0.1, 0]
            for i, v in enumerate(series.get("values", []))
        ]
        if len(corners) < 2:
            continue
        path = VMobject(stroke_color=color, stroke_width=3)
        path.set_points_as_corners(corners)
        group = VGroup(path)
        for corner in corners:
            group.add(Dot(corner, radius=0.04, color=color))
        if series.get("name"):
            name_tag = Text(series["name"], font=FONT, font_size=15, color=color)
            name_tag.move_to([x1 - 0.3, y1 + 0.2 - sindex * 0.3, 0])
            group.add(name_tag)
        elements[f"line_series:{{sindex}}"] = (group, Create)
    return elements


def _build_pie(fig):
    """扇形图面板：扇区逐个出现，占比标在扇区外，图例在右侧。"""
    labels = fig.get("labels", [])
    values = fig.get("values", [])
    total = sum(values)
    if total <= 0:
        return {{}}
    cx, cy, radius = -3.4, -0.5, 1.35
    elements = {{}}
    angle = -math.pi / 2
    lx, ly = -1.7, 1.0
    for index, value in enumerate(values):
        color = PALETTE[index % len(PALETTE)]
        sweep = value / total * math.pi * 2
        sector = Sector(radius=radius, start_angle=angle, angle=sweep,
                        fill_color=color, fill_opacity=0.85, stroke_width=1, stroke_color="#000")
        sector.shift([cx, cy, 0])
        group = VGroup(sector)
        mid = angle + sweep / 2
        if sweep / (math.pi * 2) > 0.05:
            percent = Text(f"{{round(value / total * 100)}}%", font=FONT, font_size=14, color=INK)
            percent.move_to([cx + (radius + 0.32) * math.cos(mid), cy + (radius + 0.32) * math.sin(mid), 0])
            group.add(percent)
        elements[f"pie_slice:{{index}}"] = (group, FadeIn)
        swatch = VGroup(
            Square(side_length=0.18, fill_color=color, fill_opacity=0.85, stroke_width=0).move_to([lx, ly - index * 0.38, 0]),
            Text(labels[index] if index < len(labels) else "", font=FONT, font_size=15, color=INK).next_to([lx, ly - index * 0.38, 0], RIGHT, buff=0.1),
        )
        elements[f"pie_legend:{{index}}"] = (swatch, FadeIn)
        angle = sweep + angle
    return elements


def _build_shapes(fig):
    """几何要素清单：外框 + 逐条文字，随步骤逐条出现。"""
    items = fig.get("items", [])
    if not items:
        return {{}}
    texts = [make_text(item, 3.6, font_size=19) for item in items[:6]]
    body = VGroup(*texts).arrange(DOWN, aligned_edge=LEFT, buff=0.28).move_to([-4.2, 0.2, 0])
    frame = SurroundingRectangle(body, color="#8a8f98", buff=0.25)
    elements = {{"shape_box": (frame, FadeIn)}}
    for index, text_obj in enumerate(texts):
        elements[f"shape:{{index}}:{{items[index]}}"] = (text_obj, FadeIn)
    return elements


def _build_geometry(fig):
    """真几何图形：点、连线、辅助虚线与标注，随证明步骤生长。

    点坐标按包围盒适配到左侧面板；键由元素内容决定，同一元素在
    后续段重复给出时不会重复入场。"""
    raw_points = fig.get("points") or {{}}
    names = list(raw_points.keys())
    if len(names) < 3:
        return {{}}
    coords = {{name: [float(v) for v in raw_points[name]] for name in names}}
    xs = [c[0] for c in coords.values()]
    ys = [c[1] for c in coords.values()]
    circle_info = fig.get("circle") or {{}}
    if circle_info and str(circle_info.get("center")) in coords:
        cc = coords[str(circle_info["center"])]
        radius = float(circle_info.get("r") or 0)
        xs += [cc[0] - radius, cc[0] + radius]
        ys += [cc[1] - radius, cc[1] + radius]
    cx0, cx1, cy0, cy1 = -6.2, -2.2, -2.5, 0.7
    scale = min((cx1 - cx0) / max(max(xs) - min(xs), 0.001),
                (cy1 - cy0) / max(max(ys) - min(ys), 0.001))
    midx, midy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    center = [(cx0 + cx1) / 2, (cy0 + cy1) / 2]

    def pt(name):
        x, y = coords[name]
        return np.array([center[0] + (x - midx) * scale,
                         center[1] + (y - midy) * scale, 0.0])

    def seg_key(pair):
        return "geo_segment:" + "-".join(sorted(pair))

    def seg_line(pair, dashed=False):
        p1, p2 = pt(pair[0]), pt(pair[1])
        if dashed:
            return DashedLine(p1, p2, color=INK, stroke_width=2.5, dash_length=0.1)
        return Line(p1, p2, color=INK, stroke_width=3)

    def away_label(name):
        # 名称标签往背离图形重心的方向偏，避免压在图形上
        point = pt(name)
        centroid = np.mean([pt(n) for n in names], axis=0)
        direction = point - centroid
        norm = np.linalg.norm(direction) or 1.0
        return (point + direction / norm * 0.28)

    elements = {{}}
    circle_info = fig.get("circle") or {{}}
    if circle_info:
        circle = Circle(
            arc_center=pt(str(circle_info["center"])),
            radius=float(circle_info["r"]) * scale,
            color=INK,
            stroke_width=2.5,
        )
        elements["geo_circle"] = (circle, Create)
    for index, pair in enumerate(fig.get("segments") or []):
        pair = [str(pair[0]), str(pair[1])]
        elements[seg_key(pair)] = (seg_line(pair), Create)
    for index, pair in enumerate(fig.get("aux") or []):
        pair = [str(pair[0]), str(pair[1])]
        elements[f"geo_aux:{{index}}:" + "-".join(sorted(pair))] = (seg_line(pair, dashed=True), Create)
    for name in names:
        dot = Dot(pt(name), radius=0.045, color=HL_COLOR)
        label = Text(name, font=FONT, font_size=18, color=INK).move_to(away_label(name))
        elements[f"geo_point:{{name}}"] = (VGroup(dot, label), FadeIn)
    for index, item in enumerate(fig.get("angles") or []):
        vertex, arm1, arm2 = pt(item["at"]), pt(item["to1"]), pt(item["to2"])
        angle1 = math.atan2(arm1[1] - vertex[1], arm1[0] - vertex[0])
        angle2 = math.atan2(arm2[1] - vertex[1], arm2[0] - vertex[0])
        sweep = angle2 - angle1
        while sweep > math.pi:
            sweep -= 2 * math.pi
        while sweep < -math.pi:
            sweep += 2 * math.pi
        arc = Arc(radius=0.34, start_angle=angle1, angle=sweep, color=HL_COLOR, stroke_width=2.5)
        arc.shift(vertex)
        group = VGroup(arc)
        text_value = item.get("text")
        if text_value:
            mid = angle1 + sweep / 2
            tag = Text(text_value, font=FONT, font_size=15, color=HL_COLOR)
            tag.move_to(vertex + np.array([0.58 * math.cos(mid), 0.58 * math.sin(mid), 0.0]))
            group.add(tag)
        elements[f"geo_angle:{{index}}:{{item['at']}}"] = (group, FadeIn)
    for index, item in enumerate(fig.get("rights") or []):
        vertex, arm1, arm2 = pt(item["at"]), pt(item["to1"]), pt(item["to2"])
        size = 0.16
        u1 = (arm1 - vertex)
        u1 = u1 / (np.linalg.norm(u1) or 1.0)
        u2 = (arm2 - vertex)
        u2 = u2 / (np.linalg.norm(u2) or 1.0)
        c1 = vertex + u1 * size
        c2 = vertex + (u1 + u2) * size
        c3 = vertex + u2 * size
        square = Polygon(vertex + u1 * 0.01, c1, c2, c3, stroke_color=HL_COLOR, stroke_width=2.2)
        elements[f"geo_right:{{index}}:{{item['at']}}"] = (square, FadeIn)
    for gindex, group_pairs in enumerate(fig.get("equals") or []):
        for pindex, pair in enumerate(group_pairs):
            p1, p2 = pt(pair[0]), pt(pair[1])
            mid = (p1 + p2) / 2
            direction = (p2 - p1)
            direction = direction / (np.linalg.norm(direction) or 1.0)
            perp = np.array([-direction[1], direction[0], 0.0])
            tick = Line(mid - perp * 0.09, mid + perp * 0.09, color="#52c41a", stroke_width=3)
            elements[f"geo_tick:{{gindex}}:{{pindex}}"] = (tick, FadeIn)
    return elements


def build_figure_elements(fig):
    """分镜图形 → {{键: (画面对象, 入场动画工厂)}}，键供段间差量。"""
    builders = {{
        "graph": _build_graph,
        "numberline": _build_numberline,
        "bar": _build_bar,
        "line": _build_line_chart,
        "pie": _build_pie,
        "geometry": _build_geometry,
        "shapes": _build_shapes,
    }}
    builder = builders.get(fig.get("kind"))
    if builder is None:
        return {{}}
    try:
        return builder(fig)
    except Exception:
        # 单个图形构建失败不拖垮整片渲染：本段退回无图形画面
        return {{}}


class {scene_class}(Scene):
    """逐段推进的讲题画面：一切动画时长都从本段音频预算里扣。"""

    def construct(self):
        self.board = {{}}          # 板书行文本 -> 画面对象
        self.figure_elements = {{}}  # 元素键 -> (画面对象, 入场动画工厂)
        self.current_figure = None
        self.rects = []

        scenes = DATA["scenes"]
        title = Text(DATA["title"], font=FONT, font_size=32, color=HL_COLOR)
        title.to_edge(UP, buff=0.25)

        self.remaining = scenes[0]["duration"]
        self._play(FadeIn(title), cost=min(0.8, max(self.remaining * 0.3, 0.1)))
        for index, scene in enumerate(scenes):
            # 首段预算已包含标题入场，后续各段各领各的
            if index > 0:
                self.remaining = scene["duration"]
            self._clear_rects()
            self._figure_pass(scene["figure"])
            self._board_pass(scene["lines"], bool(self.figure_elements))
            self._highlight_pass(scene)
            self._wait_rest()

    def _play(self, *animations, cost):
        """跑一批动画，耗时按 cost 从本段预算扣减，预算见底也不停摆。"""
        run = min(cost, max(self.remaining, 0.05))
        self.remaining -= run
        if animations:
            self.play(*animations, run_time=run)

    def _wait_rest(self):
        if self.remaining > 0.05:
            self.wait(self.remaining)
            self.remaining = 0.0

    def _clear_rects(self):
        if self.rects:
            self._play(FadeOut(VGroup(*self.rects)), cost=0.3)
            self.rects = []

    def _figure_pass(self, fig):
        """图形随步骤生长：元素级差量——新元素按类型入场（曲线描画、
        柱子生长、点浮现），消失元素淡出，保留元素原位不动。分镜
        漏给后续段时保留现有图形，与板书同一哲学。"""
        if fig is None:
            return
        if fig == self.current_figure:
            return
        new_elements = build_figure_elements(fig)
        gone = [key for key in self.figure_elements if key not in new_elements]
        if gone:
            self._play(
                *[FadeOut(self.figure_elements[key][0]) for key in gone], cost=0.35
            )
            for key in gone:
                self.figure_elements.pop(key)
        entering = [
            (obj, animator)
            for key, (obj, animator) in new_elements.items()
            if key not in self.figure_elements
        ]
        if entering:
            animations = [animator(obj) for obj, animator in entering]
            self._play(*animations, cost=min(0.3 + 0.3 * len(animations), 1.8))
        merged = {{}}
        for key, item in new_elements.items():
            # 保留元素沿用场景里的旧对象（外观全同），只登记新元素
            merged[key] = self.figure_elements.get(key, item)
        self.figure_elements = merged
        self.current_figure = fig

    def _board_pass(self, lines, has_figure):
        """板书全量状态差量过渡：新增淡入、消失淡出、保留行归位。"""
        left_x = BOARD_LEFT_X if has_figure else LINE_LEFT_X
        width = BOARD_WIDTH if has_figure else 13.0
        current = lines[:LINE_MAX]
        gone = [text for text in self.board if text not in current]
        if gone:
            self._play(*[FadeOut(self.board[text]) for text in gone], cost=0.4)
            for text in gone:
                self.board.pop(text)
        animations = []
        for row, text in enumerate(current):
            target = np.array([left_x + width / 2, LINE_START_Y - row * LINE_STEP, 0.0])
            obj = self.board.get(text)
            if obj is None:
                obj = make_text(text, width)
                obj.move_to(target)
                self.board[text] = obj
                animations.append(FadeIn(obj))
            elif not np.allclose(obj.get_center(), target, atol=0.01):
                animations.append(obj.animate.move_to(target))
        if animations:
            self._play(*animations, cost=min(0.8, 0.25 + 0.15 * len(animations)))

    def _highlight_pass(self, scene):
        """effect=highlight 或给了行号时，给目标行画强调框。"""
        for row_no in scene["highlight"]:
            if not 1 <= row_no <= len(scene["lines"]):
                continue
            obj = self.board.get(scene["lines"][row_no - 1])
            if obj is None:
                continue
            self.rects.append(SurroundingRectangle(obj, color=HL_COLOR, buff=0.08))
        if self.rects:
            self._play(*[Create(rect) for rect in self.rects], cost=0.4)
'''


def build_scene_code(storyboard: dict, scene_times: list[dict]) -> str:
    """分镜与段表合成完整场景代码，DATA 注入每段时长。"""
    payload = {
        "title": storyboard["title"],
        "scenes": [
            {
                "phase": scene["phase"],
                "effect": scene["effect"],
                "lines": scene["lines"],
                "highlight": scene["highlight"],
                "figure": scene["figure"],
                "duration": scene_times[index]["duration"],
            }
            for index, scene in enumerate(storyboard["scenes"])
        ],
    }
    return f"DATA = {payload!r}\n\n\n{_TEMPLATE.format(scene_class=SCENE_CLASS)}"

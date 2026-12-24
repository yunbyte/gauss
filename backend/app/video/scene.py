"""讲题视频的 Manim 模板场景：分镜数据 + 固定模板代码合成场景文件。

模板是本模块内置的常量代码，分镜 JSON 以字面量注入 DATA；场景按
段推进，每段时长取自音频时钟的段表。板书是全量状态，段间做差量
过渡（新增行淡入、消失行淡出、保留行平移归位），所有动画的
run_time 都从该段预算里扣减，剩余时间定格等待——画面长度因此
跟随音频而不是反过来。

函数图像经 sympy 解析表达式（隐式乘法、Unicode 上标），取值包
安全壳防定义域外异常拖垮整片渲染。
"""

from __future__ import annotations

SCENE_CLASS = "GaussVideo"

# 有图形时板书行的右边界(x)，图形面板从其右侧布置
FIG_LEFT = 0.6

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
GRAPH_COLOR = "#4da3ff"
POINT_COLOR = "#ff6b6b"
LINE_LEFT_X = -6.5
LINE_START_Y = 2.35
LINE_STEP = 0.55
LINE_MAX = 8
FIG_LEFT = {fig_left}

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


def build_figure(fig):
    """图形面板：函数图像或几何要素清单，布置在画面右侧。"""
    if fig["kind"] == "graph":
        ax = Axes(
            x_range=[-6, 6, 2],
            y_range=[-6, 6, 2],
            x_length=4.6,
            y_length=4.6,
            axis_config={{"stroke_width": 2}},
        ).move_to([4.1, -0.7, 0])
        group = VGroup(ax)
        fn = parse_graph_fn(fig["expr"])
        group.add(ax.plot(fn, x_range=[-5.6, 5.6], color=GRAPH_COLOR, stroke_width=3))
        label = Text(fig["expr"], font=FONT, font_size=20, color=GRAPH_COLOR)
        label.next_to(ax, UP, buff=0.15)
        group.add(label)
        for point in fig.get("points", []):
            dot = Dot(ax.c2p(point["x"], point["y"]), color=POINT_COLOR, radius=0.07)
            tag = Text(point["label"], font=FONT, font_size=18, color=POINT_COLOR)
            tag.next_to(dot, UR, buff=0.08)
            group.add(dot, tag)
        return group
    items = VGroup(*[Text(text, font=FONT, font_size=22) for text in fig["items"]])
    items.arrange(DOWN, aligned_edge=LEFT, buff=0.3)
    frame = SurroundingRectangle(items, color="#8a8f98", buff=0.25)
    return VGroup(items, frame).move_to([4.2, 0.3, 0])


class {scene_class}(Scene):
    """逐段推进的讲题画面：一切动画时长都从本段音频预算里扣。"""

    def construct(self):
        self.board = {{}}          # 板书行文本 -> 画面对象
        self.figure_group = None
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
            self._board_pass(scene["lines"], self.figure_group is not None)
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
        """图形常驻过渡：一旦出现就保留到底（与解题板书同哲学），
        内容变化时整体替换；分镜数据漏给后续段也不影响画面。"""
        if fig is None or fig == self.current_figure:
            return
        if self.figure_group is not None:
            self._play(FadeOut(self.figure_group), cost=0.4)
        self.figure_group = build_figure(fig)
        self._play(FadeIn(self.figure_group), cost=0.5)
        self.current_figure = fig

    def _board_pass(self, lines, has_figure):
        """板书全量状态差量过渡：新增淡入、消失淡出、保留行归位。"""
        width = (FIG_LEFT - 1.0) - LINE_LEFT_X if has_figure else 13.0
        current = lines[:LINE_MAX]
        gone = [text for text in self.board if text not in current]
        if gone:
            self._play(*[FadeOut(self.board[text]) for text in gone], cost=0.4)
            for text in gone:
                self.board.pop(text)
        animations = []
        for row, text in enumerate(current):
            target = np.array([LINE_LEFT_X + width / 2, LINE_START_Y - row * LINE_STEP, 0.0])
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
    return f"DATA = {payload!r}\n\n\n{_TEMPLATE.format(fig_left=FIG_LEFT, scene_class=SCENE_CLASS)}"

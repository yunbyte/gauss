"""解答中的图形数据：提取、核对与预计算采样点。

模型在解答里用 ```gauss-figure 围栏代码块输出「画什么」的 JSON，
本模块逐块核对：格式合法、表达式可解析且只含白名单函数、关键点
确实落在某条曲线上、统计数字合法；核对不过的块整体删除（宁缺毋
滥），合法的块把曲线采样点补进 JSON（渲染端不解析表达式，只画
点）。视频侧不复用这些块，分镜有自己的图形体系，生成前另行剥掉。
"""

from __future__ import annotations

import json
import math
import re

FENCE_RE = re.compile(r"```gauss-figure[ \t]*\n(?P<body>.*?)```", re.DOTALL)
MAX_FIGURES = 2
MAX_BLOCK_CHARS = 4000
POINT_TOLERANCE = 0.3
_CURVE_MAX = 3
_POINT_MAX = 4
_POINT_LABEL_MAX = 6
_RANGE_DEFAULT = [-8.0, 8.0]
_RANGE_LIMIT = 30.0
_Y_CLIP = 15.0
_SAMPLES_PER_CURVE = 200


class FigureError(ValueError):
    """单个图形块核对不过：带给人看的原因短语。"""


def parse_curve(expr: str):
    """y= 表达式转 sympy 表达式（figures 自己的核对与分镜校验共用）。

    非法字符、未白名单函数、非 x 变量都抛 FigureError。
    """
    return _expr_to_sympy(expr)


def curve_value(expr: str, x: float) -> float:
    """曲线上 x 处的 y 值；取不到（定义域外、非有限）抛 FigureError。"""
    import sympy as sp

    parsed = parse_curve(expr)
    fn = sp.lambdify(sp.Symbol("x"), parsed, modules=["math"])
    try:
        out = float(fn(x))
    except Exception as exc:  # noqa: BLE001 定义域外等取值异常
        raise FigureError(f"表达式在 x={x:g} 处取不到值") from exc
    if not math.isfinite(out):
        raise FigureError(f"表达式在 x={x:g} 处取不到有限值")
    return out

# 白名单函数名；其余字母序列（log、bad、别的变量名）都会在掩码检查里被拒
_ALLOWED_NAME_RE = re.compile(r"sqrt|sin|cos|tan|abs|pi")
# 掩码后允许剩下的字符：数字、x、运算符、括号与函数占位符
_ALLOWED_CHARS_RE = re.compile(r"[0-9x+\-*/().#]+")


def _normalize_expr(expr: str) -> str:
    """y= 表达式规范化为 ASCII 写法；字符不在白名单直接拒绝。

    先做 Unicode 替换（上标、√、π、全角括号、数学减号），再把白名单
    函数名掩成占位符，剩余字符必须是数字、x 与运算符——这样 log、
    别的变量名等统统过不去，而 4x、x**2、sqrt(x) 都能通过。
    """
    body = expr.split("=", 1)[1] if "=" in expr else expr
    body = body.strip().replace(" ", "")
    if not body:
        raise FigureError("表达式为空")
    normalized = (
        body.replace("²", "**2")
        .replace("³", "**3")
        .replace("⁴", "**4")
        .replace("·", "*")
        .replace("^", "**")
        .replace("π", "pi")
        .replace("−", "-")
        .replace("（", "(")
        .replace("）", ")")
    )
    normalized = re.sub(r"√\s*\(", "sqrt(", normalized)
    normalized = re.sub(r"√\s*([0-9x.]+)", r"sqrt(\1)", normalized)
    masked = _ALLOWED_NAME_RE.sub("#", normalized)
    if not re.fullmatch(f"{_ALLOWED_CHARS_RE.pattern}+", masked):
        raise FigureError(f"表达式含不允许的记号：{expr[:24]}")
    return normalized


def _expr_to_sympy(expr: str):
    """y= 表达式转 sympy 表达式；非法字符、未白名单函数、非 x 变量都拒绝。"""
    import sympy as sp
    from sympy.parsing.sympy_parser import (
        implicit_multiplication_application,
        parse_expr,
        standard_transformations,
    )

    normalized = _normalize_expr(expr)
    transformations = standard_transformations + (implicit_multiplication_application,)
    # 字符白名单已保证除白名单函数名外不允许任何字母，这里可以放心用
    # sympy 的自身命名空间做求值环境（Integer 等基础符号在其中）
    parsed = parse_expr(
        normalized,
        transformations=transformations,
        local_dict={"x": sp.Symbol("x"), "pi": sp.pi, "sqrt": sp.sqrt,
                    "sin": sp.sin, "cos": sp.cos, "tan": sp.tan, "abs": sp.Abs},
        global_dict=sp.__dict__.copy(),
    )
    free = {str(s) for s in parsed.free_symbols}
    if free - {"x"}:
        raise FigureError(f"表达式含除 x 外的变量：{sorted(free)}")
    used = {f.func.__name__ for f in parsed.atoms(sp.Function)}
    if not used <= {"sqrt", "sin", "cos", "tan", "Abs"}:
        raise FigureError(f"表达式用了不在白名单里的函数：{sorted(used - {'sqrt', 'sin', 'cos', 'tan', 'Abs'})}")
    return parsed


def _curve_samples(parsed, low: float, high: float) -> tuple[list[list[float]], list[float]]:
    """一条曲线在 [low, high] 的采样：分段折线（断点处切开）与 y 值序列。"""
    import sympy as sp

    fn = sp.lambdify(sp.Symbol("x"), parsed, modules=["math"])

    def safe(value: float) -> float:
        try:
            out = fn(value)
        except Exception:
            return float("nan")
        if isinstance(out, complex) or isinstance(out, bool):
            return float("nan")
        out = float(out)
        return out if math.isfinite(out) and abs(out) <= 100.0 else float("nan")

    count = _SAMPLES_PER_CURVE
    xs = [low + (high - low) * i / (count - 1) for i in range(count)]
    ys = [safe(x) for x in xs]
    segments: list[list[list[float]]] = []
    current: list[list[float]] = []
    last_y: float | None = None
    for x, y in zip(xs, ys):
        if math.isnan(y):
            if current:
                segments.append(current)
                current = []
            last_y = None
            continue
        y_clipped = max(min(y, _Y_CLIP), -_Y_CLIP)
        # 相邻两点跳变过大视为断点（如 1/x 在 0 附近），不连线
        if last_y is not None and abs(y - last_y) > 6.0:
            if current:
                segments.append(current)
            current = []
        current.append([round(x, 3), round(y_clipped, 3)])
        last_y = y
    if current:
        segments.append(current)
    return segments, [y for y in ys if not math.isnan(y)]


def _validate_graph(data: dict) -> dict:
    curves_raw = data.get("curves")
    if not isinstance(curves_raw, list) or not (1 <= len(curves_raw) <= _CURVE_MAX):
        raise FigureError(f"curves 须为 1~{_CURVE_MAX} 条的数组")
    curves = []
    parsed_list = []
    for item in curves_raw:
        if not isinstance(item, dict):
            raise FigureError("curves 元素须是对象")
        expr = item.get("expr")
        if not isinstance(expr, str) or not expr.strip():
            raise FigureError("curves 元素缺 expr")
        if len(expr) > 40:
            raise FigureError(f"expr 超过 40 字：{expr[:24]}…")
        parsed = _expr_to_sympy(expr)
        parsed_list.append(parsed)
        curves.append({"expr": expr.strip()})
    rng = data.get("range", _RANGE_DEFAULT)
    if not isinstance(rng, list) or len(rng) != 2:
        raise FigureError("range 须为 [下限, 上限]")
    try:
        low, high = float(rng[0]), float(rng[1])
    except (TypeError, ValueError):
        raise FigureError("range 须为数字")
    if not (-_RANGE_LIMIT <= low < high <= _RANGE_LIMIT) or high - low < 4:
        raise FigureError(f"range 不合法：{rng}")
    for low_high in (low, high):
        if not math.isfinite(low_high):
            raise FigureError("range 须为有限数字")

    points = []
    points_raw = data.get("points", [])
    if not isinstance(points_raw, list) or len(points_raw) > _POINT_MAX:
        raise FigureError(f"points 须为不超过 {_POINT_MAX} 个的数组")
    for item in points_raw:
        if not isinstance(item, dict) or "x" not in item or "y" not in item:
            raise FigureError("points 元素须含数字 x 与 y")
        try:
            px, py = float(item["x"]), float(item["y"])
        except (TypeError, ValueError):
            raise FigureError(f"points 坐标须是数字：{item!r}")
        if not (math.isfinite(px) and math.isfinite(py)):
            raise FigureError(f"points 坐标须是有限数字：{item!r}")
        label = str(item.get("label", ""))[:_POINT_LABEL_MAX]
        points.append({"x": px, "y": py, "label": label})
    # 宁缺毋滥：每个关键点都必须落在某条曲线上，否则整块删除
    import sympy as sp

    fns = [sp.lambdify(sp.Symbol("x"), parsed, modules=["math"]) for parsed in parsed_list]
    for point in points:
        best = float("inf")
        for fn in fns:
            try:
                gap = abs(float(fn(point["x"])) - point["y"])
            except Exception:
                continue
            best = min(best, gap)
        if not math.isfinite(best) or best > POINT_TOLERANCE:
            raise FigureError(
                f"关键点 ({point['x']:g},{point['y']:g}) 不在曲线上（最近距离 {best:.2f}）"
            )

    segments_all = []
    for index, parsed in enumerate(parsed_list):
        segments, _ = _curve_samples(parsed, low, high)
        if not segments or all(len(seg) < 2 for seg in segments):
            raise FigureError(f"曲线在给定范围内画不出来：{curves[index]['expr']}")
        segments_all.append(segments)
    for index, segments in enumerate(segments_all):
        curves[index]["segments"] = segments
    return {
        "kind": "graph",
        "curves": curves,
        "points": points,
        "range": [low, high],
    }


def _finite_or_inf(value, side: str, key: str) -> float | str:
    if value in ("-∞", "∞", "-inf", "inf"):
        if side == "from" and value not in ("-∞", "-inf"):
            raise FigureError(f"{key} 端点不能是正无穷")
        if side == "to" and value not in ("∞", "inf"):
            raise FigureError(f"{key} 端点不能是负无穷")
        return "-∞" if value in ("-∞", "-inf") else "∞"
    try:
        out = float(value)
    except (TypeError, ValueError):
        raise FigureError(f"{key} 端点须是数字或无穷：{value!r}")
    if not math.isfinite(out) or abs(out) > 1e6:
        raise FigureError(f"{key} 端点须是有限数字：{value!r}")
    return out


def _validate_numberline(data: dict) -> dict:
    intervals_raw = data.get("intervals")
    if not isinstance(intervals_raw, list) or not (1 <= len(intervals_raw) <= 3):
        raise FigureError("intervals 须为 1~3 段的数组")
    intervals = []
    for item in intervals_raw:
        if not isinstance(item, dict):
            raise FigureError("intervals 元素须是对象")
        low = _finite_or_inf(item.get("from"), "from", "interval")
        high = _finite_or_inf(item.get("to"), "to", "interval")
        if isinstance(low, float) and isinstance(high, float) and low >= high:
            raise FigureError(f"interval 的 from 须小于 to：{item!r}")
        intervals.append({
            "from": low,
            "to": high,
            "from_open": bool(item.get("from_open", True)),
            "to_open": bool(item.get("to_open", True)),
        })
    label = data.get("label")
    if label is not None:
        label = str(label)[:16]
    points = []
    for item in data.get("points", []) or []:
        if not isinstance(item, dict) or "x" not in item:
            raise FigureError("points 元素须含数字 x")
        try:
            px = float(item["x"])
        except (TypeError, ValueError):
            raise FigureError(f"points 坐标须是数字：{item!r}")
        points.append({"x": px, "label": str(item.get("label", ""))[:8]})
    return {"kind": "numberline", "intervals": intervals, "label": label or "", "points": points}


def _validate_bar(data: dict) -> dict:
    categories, values = _paired_strings_numbers(data, "categories", "values", 1, 12)
    if any(v < 0 for v in values):
        raise FigureError("条形图的数值不能为负")
    return {
        "kind": "bar",
        "title": str(data.get("title", ""))[:16],
        "ylabel": str(data.get("ylabel", ""))[:8],
        "categories": categories,
        "values": values,
    }


def _validate_line(data: dict) -> dict:
    xlabels = data.get("xlabels")
    if not isinstance(xlabels, list) or not (2 <= len(xlabels) <= 12):
        raise FigureError("xlabels 须为 2~12 项的数组")
    xlabels = [str(item)[:8] for item in xlabels]
    series_raw = data.get("series")
    if not isinstance(series_raw, list) or not (1 <= len(series_raw) <= 3):
        raise FigureError("series 须为 1~3 组的数组")
    series = []
    for item in series_raw:
        values = _number_list(item.get("values") if isinstance(item, dict) else None, "series.values")
        if len(values) != len(xlabels):
            raise FigureError("series.values 与 xlabels 长度不一致")
        series.append({"name": str(item.get("name", ""))[:8] if isinstance(item, dict) else "", "values": values})
    return {
        "kind": "line",
        "title": str(data.get("title", ""))[:16],
        "ylabel": str(data.get("ylabel", ""))[:8],
        "xlabels": xlabels,
        "series": series,
    }


def _validate_pie(data: dict) -> dict:
    labels, values = _paired_strings_numbers(data, "labels", "values", 2, 8)
    if any(v < 0 for v in values) or sum(values) <= 0:
        raise FigureError("扇形图的数值须非负且不全为零")
    return {
        "kind": "pie",
        "title": str(data.get("title", ""))[:16],
        "labels": labels,
        "values": values,
    }


def _paired_strings_numbers(data: dict, labels_key: str, values_key: str,
                           low: int, high: int) -> tuple[list[str], list[float]]:
    labels = data.get(labels_key)
    if not isinstance(labels, list) or not (low <= len(labels) <= high):
        raise FigureError(f"{labels_key} 须为 {low}~{high} 项的数组")
    labels = [str(item)[:8] for item in labels]
    values = _number_list(data.get(values_key), values_key)
    if len(values) != len(labels):
        raise FigureError(f"{values_key} 与 {labels_key} 长度不一致")
    return labels, values


def _number_list(raw, key: str) -> list[float]:
    if not isinstance(raw, list) or not raw:
        raise FigureError(f"{key} 须为非空数字数组")
    out = []
    for item in raw:
        try:
            value = float(item)
        except (TypeError, ValueError):
            raise FigureError(f"{key} 须是数字：{item!r}")
        if not math.isfinite(value):
            raise FigureError(f"{key} 须是有限数字：{item!r}")
        out.append(value)
    return out


# ---------- 几何示意图 ----------

# 几何标注与实际几何的容差：角度差不超过 4°、直角 5°、等长 5%
GEOMETRY_ANGLE_TOLERANCE = 4.0
GEOMETRY_RIGHT_TOLERANCE = 5.0
GEOMETRY_EQUAL_TOLERANCE = 0.05
_GEOMETRY_POINT_MAX = 9
_GEOMETRY_NAME_MAX = 3
_GEOMETRY_BOX = (-6.0, 6.0, -4.0, 4.0)
_GEOMETRY_SEGMENT_MAX = 10
_GEOMETRY_AUX_MAX = 3
_GEOMETRY_ANGLE_MAX = 6
_GEOMETRY_RIGHT_MAX = 4
_GEOMETRY_EQUAL_MAX = 2
_DEGREE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*°")


def _point_at(points: dict, name) -> tuple[float, float]:
    if not isinstance(name, str) or name not in points:
        raise FigureError(f"引用了未定义的点：{name!r}")
    return tuple(points[name])


def _angle_of(vertex: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float]) -> float:
    """顶点处两条臂的夹角（度，0~180）。"""
    v1 = (p1[0] - vertex[0], p1[1] - vertex[1])
    v2 = (p2[0] - vertex[0], p2[1] - vertex[1])
    norm = math.hypot(*v1) * math.hypot(*v2)
    if norm == 0:
        raise FigureError("角度的两条臂与顶点重合")
    cosine = (v1[0] * v2[0] + v1[1] * v2[1]) / norm
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def _segment_length(p1: tuple[float, float], p2: tuple[float, float]) -> float:
    return math.hypot(p2[0] - p1[0], p2[1] - p1[1])


def _as_finite(value) -> float | None:
    """数字或 None（布尔、非数字、非有限值都算 None）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _validate_geometry(raw) -> dict:
    """几何示意图：点坐标 + 连线 + 辅助段 + 角度/直角/等长标注。

    模型给元素与标注值，程序按坐标核对标注与实际几何是否一致
    （角度 4°、直角 5°、等长 5%），对不上整块拒绝——图形必须
    与题目条件相符，宁缺毋滥。
    """
    raw_points = raw.get("points")
    if not isinstance(raw_points, dict) or not (3 <= len(raw_points) <= _GEOMETRY_POINT_MAX):
        raise FigureError(f"points 须为 3~{_GEOMETRY_POINT_MAX} 个点的对象（名称: [x, y]）")
    points: dict[str, tuple[float, float]] = {}
    bx0, bx1, by0, by1 = _GEOMETRY_BOX
    for name, coords in raw_points.items():
        name = str(name)[:_GEOMETRY_NAME_MAX]
        if not isinstance(coords, list) or len(coords) != 2:
            raise FigureError(f"点 {name} 的坐标须是 [x, y]")
        x = _as_finite(coords[0])
        y = _as_finite(coords[1])
        if x is None or y is None:
            raise FigureError(f"点 {name} 的坐标须是数字：{coords!r}")
        if not (bx0 <= x <= bx1 and by0 <= y <= by1):
            raise FigureError(f"点 {name} 的坐标超出画面范围：({x:g}, {y:g})")
        points[name] = (x, y)
    if len(points) < 3:
        raise FigureError("points 至少需要 3 个不同的点")

    def pairs_of(value, limit: int, name: str) -> list[tuple[str, str]]:
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > limit:
            raise FigureError(f"{name} 须为不超过 {limit} 条的数组")
        out = []
        for pair in value:
            # 模型常把线段写成 "AB" 字符串：两个字母都是已定义的点名时展开
            if isinstance(pair, str) and len(pair) == 2 and all(
                ch in points for ch in pair
            ):
                pair = [pair[0], pair[1]]
            if not isinstance(pair, list) or len(pair) != 2:
                raise FigureError(f"{name} 元素须是 [点, 点]：{pair!r}")
            p1 = _point_at(points, pair[0])
            p2 = _point_at(points, pair[1])
            if p1 == p2:
                raise FigureError(f"{name} 的两个端点相同：{pair!r}")
            out.append((str(pair[0]), str(pair[1])))
        return out

    segments = pairs_of(raw.get("segments"), _GEOMETRY_SEGMENT_MAX, "segments")
    circle_raw = raw.get("circle")
    circle: dict = {}
    if circle_raw is not None:
        # 模型常把圆包进单元素数组（与 segments 的数组形态一致），展开兼容
        if isinstance(circle_raw, list) and len(circle_raw) == 1 and isinstance(circle_raw[0], dict):
            circle_raw = circle_raw[0]
        # 兼容两种写法：{"center": "O", "r": 2} 与 ["O", 2]
        center_name, radius = None, None
        if isinstance(circle_raw, dict):
            center_name = circle_raw.get("center")
            radius = _as_finite(circle_raw.get("r"))
        elif isinstance(circle_raw, list) and len(circle_raw) == 2:
            center_name = circle_raw[0]
            radius = _as_finite(circle_raw[1])
        if center_name is None or radius is None:
            raise FigureError('circle 须为 {"center": 圆心点名, "r": 半径}')
        _point_at(points, center_name)
        if not 0.2 <= radius <= 10:
            raise FigureError(f"circle 的半径须在 0.2~10 之间：{radius!r}")
        circle = {"center": str(center_name), "r": radius}
    if len(segments) < 3 and not circle:
        raise FigureError("segments 至少 3 条连线（一个图形需要有形状）；画圆时给 circle 元素")

    # 辅助段：支持 ["C","D"]、"CD" 与带约束的对象。约束由程序精确满足：
    # parallel_to 对齐方向、through 平移过指定点、foot_on 把端点投影到线段
    # 上（垂足）——坐标不必由模型摆准，画出来的辅助线天然满足声明。
    aux_out: list[dict] = []
    for item in (raw.get("aux") or [])[:_GEOMETRY_AUX_MAX]:
        through = None
        parallel_to = None
        foot_on = None
        if isinstance(item, dict):
            pair = item.get("points")
            through = item.get("through")
            parallel_to = item.get("parallel_to")
            foot_on = item.get("foot_on")
        else:
            pair = item
        if isinstance(pair, str) and len(pair) == 2 and all(ch in points for ch in pair):
            pair = [pair[0], pair[1]]
        if not isinstance(pair, list) or len(pair) != 2:
            raise FigureError(f"aux 元素须是 [点, 点] 或带约束的对象：{item!r}")
        p1 = _point_at(points, pair[0])
        p2 = _point_at(points, pair[1])
        if p1 == p2:
            raise FigureError(f"aux 的两个端点相同：{pair!r}")
        name1, name2 = str(pair[0]), str(pair[1])
        if parallel_to is not None:
            if not (isinstance(parallel_to, list) and len(parallel_to) == 2):
                raise FigureError(f"aux.parallel_to 须是 [点, 点]：{parallel_to!r}")
            q1 = _point_at(points, parallel_to[0])
            q2 = _point_at(points, parallel_to[1])
            length = _segment_length(q1, q2)
            if length == 0:
                raise FigureError("aux.parallel_to 的两个端点相同")
            ux, uy = (q2[0] - q1[0]) / length, (q2[1] - q1[1]) / length
            half = _segment_length(p1, p2) / 2
            mid = ((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2)
            p1 = (mid[0] - ux * half, mid[1] - uy * half)
            p2 = (mid[0] + ux * half, mid[1] + uy * half)
        if through is not None:
            # 与 foot_on 互斥；端点若被连线引用则不能整线平移（会拉断连线）
            if foot_on is not None:
                raise FigureError("aux 的 through 与 foot_on 不能同时使用")
            anchor = _point_at(points, through)
            dx, dy = p2[0] - p1[0], p2[1] - p1[1]
            norm = math.hypot(dx, dy) or 1.0
            ux, uy = dx / norm, dy / norm
            t = (anchor[0] - p1[0]) * ux + (anchor[1] - p1[1]) * uy
            foot = (p1[0] + ux * t, p1[1] + uy * t)
            shift = (anchor[0] - foot[0], anchor[1] - foot[1])
            referenced = any(
                name1 in pair or name2 in pair for pair in segments
            )
            if referenced:
                raise FigureError(
                    f"辅助段端点 {name1}/{name2} 同时被连线引用，无法平移过 {through}；"
                    "请给辅助段换两个独立的点名"
                )
            p1 = (p1[0] + shift[0], p1[1] + shift[1])
            p2 = (p2[0] + shift[0], p2[1] + shift[1])
            # 端点是自由点：平移后的坐标写回，点标签跟着线走
            points[name1] = p1
            points[name2] = p2
        if foot_on is not None:
            if not (isinstance(foot_on, list) and len(foot_on) == 2):
                raise FigureError(f"aux.foot_on 须是 [点, 点]（所垂直的线段）：{foot_on!r}")
            q1 = _point_at(points, foot_on[0])
            q2 = _point_at(points, foot_on[1])
            length = _segment_length(q1, q2)
            if length == 0:
                raise FigureError("aux.foot_on 的两个端点相同")
            ux, uy = (q2[0] - q1[0]) / length, (q2[1] - q1[1]) / length
            t = (p1[0] - q1[0]) * ux + (p1[1] - q1[1]) * uy
            proj1 = (q1[0] + ux * t, q1[1] + uy * t)
            d1 = _segment_length(p1, proj1)
            t2 = (p2[0] - q1[0]) * ux + (p2[1] - q1[1]) * uy
            proj2 = (q1[0] + ux * t2, q1[1] + uy * t2)
            d2 = _segment_length(p2, proj2)
            # 距线段投影更近的端点视为垂足，吸附到垂足位置（共享引用的
            # 命名点随之更新，A-D、D-B 这类连线会一起贴合）
            snapped_name = name1 if d1 <= d2 else name2
            foot_d = min(d1, d2)
            if foot_d > 0.6:
                raise FigureError(
                    f"垂足约束不符：端点距线段约 {foot_d:.2f}，请把端点放到线段附近"
                )
            points[snapped_name] = proj1 if snapped_name == name1 else proj2
        aux_out.append([name1, name2])

    # 无约束自由虚线段的意图推断：中学证明题最常见的辅助线是「过某个
    # 顶点作对边的平行线」。虚线段若与某条实线边接近平行（≤8°）且贴近
    # 一个不在这条边上的顶点（≤0.9），吸附为「过该顶点、平行于该边」
    # 的精确辅助线——模型坐标摆歪也自动校正；证据不足则保持原样。
    solid_lines = [(p1, p2) for a, b in segments for p1, p2 in [(_point_at(points, a), _point_at(points, b))]]
    for item in aux_out:
        p1, p2 = _point_at(points, item[0]), _point_at(points, item[1])
        aux_len = _segment_length(p1, p2)
        if aux_len == 0:
            continue
        aux_dir = ((p2[0] - p1[0]) / aux_len, (p2[1] - p1[1]) / aux_len)
        best: tuple[float, str, tuple, tuple] | None = None
        for seg_a, seg_b in solid_lines:
            seg_len = _segment_length(seg_a, seg_b)
            if seg_len == 0:
                continue
            seg_dir = ((seg_b[0] - seg_a[0]) / seg_len, (seg_b[1] - seg_a[1]) / seg_len)
            cosine = abs(aux_dir[0] * seg_dir[0] + aux_dir[1] * seg_dir[1])
            if cosine < 0.99:  # 不接近平行（约 8° 内）
                continue
            for vertex_name in points:
                # 辅助线自身的端点不是候选顶点（它们到线的距离恒为 0，
                # 会把真正的顶点挤掉）
                if vertex_name in (item[0], item[1]):
                    continue
                vertex = points[vertex_name]
                if vertex in (seg_a, seg_b):
                    continue  # 顶点在平行的边上，谈不上「过顶点作对边平行线」
                distance = abs(
                    (vertex[0] - p1[0]) * aux_dir[1] - (vertex[1] - p1[1]) * aux_dir[0]
                )
                if distance <= 0.9 and (best is None or distance < best[0]):
                    best = (distance, vertex_name, seg_a, seg_b)
        if best is not None:
            _, vertex_name, seg_a, seg_b = best
            seg_len = _segment_length(seg_a, seg_b)
            ux, uy = (seg_b[0] - seg_a[0]) / seg_len, (seg_b[1] - seg_a[1]) / seg_len
            vertex = points[vertex_name]
            half = aux_len / 2
            points[item[0]] = (vertex[0] - ux * half, vertex[1] - uy * half)
            points[item[1]] = (vertex[0] + ux * half, vertex[1] + uy * half)

    aux = aux_out

    angles_raw = raw.get("angles") or []
    if not isinstance(angles_raw, list) or len(angles_raw) > _GEOMETRY_ANGLE_MAX:
        raise FigureError(f"angles 须为不超过 {_GEOMETRY_ANGLE_MAX} 条的数组")
    angles = []
    for item in angles_raw:
        if not isinstance(item, dict):
            raise FigureError("angles 元素须是对象")
        vertex = _point_at(points, item.get("at"))
        arm1 = _point_at(points, item.get("to1"))
        arm2 = _point_at(points, item.get("to2"))
        measured = _angle_of(vertex, arm1, arm2)
        text = str(item.get("text", "")).replace("**", "").strip()[:8]
        degree = _DEGREE_RE.search(text)
        if degree:
            declared = float(degree.group(1))
            if abs(measured - declared) > GEOMETRY_ANGLE_TOLERANCE:
                raise FigureError(
                    f"角 {item.get('at')} 标注 {text}，但图上实际约 {measured:.1f}°；"
                    "请按标注值调整坐标或改标注"
                )
        angles.append({
            "at": item.get("at"), "to1": item.get("to1"), "to2": item.get("to2"),
            "text": text,
        })

    rights_raw = raw.get("rights") or []
    if not isinstance(rights_raw, list) or len(rights_raw) > _GEOMETRY_RIGHT_MAX:
        raise FigureError(f"rights 须为不超过 {_GEOMETRY_RIGHT_MAX} 条的数组")
    rights = []
    for item in rights_raw:
        if not isinstance(item, dict):
            raise FigureError("rights 元素须是对象")
        vertex = _point_at(points, item.get("at"))
        arm1 = _point_at(points, item.get("to1"))
        arm2 = _point_at(points, item.get("to2"))
        measured = _angle_of(vertex, arm1, arm2)
        if abs(measured - 90.0) > GEOMETRY_RIGHT_TOLERANCE:
            raise FigureError(
                f"直角标记在 {item.get('at')}，但图上实际约 {measured:.1f}°；"
                "请调整坐标使两条臂垂直，或去掉直角标记"
            )
        rights.append({"at": item.get("at"), "to1": item.get("to1"), "to2": item.get("to2")})

    equals_raw = raw.get("equals") or []
    if not isinstance(equals_raw, list) or len(equals_raw) > _GEOMETRY_EQUAL_MAX:
        raise FigureError(f"equals 须为不超过 {_GEOMETRY_EQUAL_MAX} 组的数组")
    equals = []
    for group in equals_raw:
        if not isinstance(group, list) or not (2 <= len(group) <= 3):
            raise FigureError("equals 每组须有 2~3 对线段")
        pairs = pairs_of(group, 3, "equals 组")
        lengths = [_segment_length(_point_at(points, a), _point_at(points, b)) for a, b in pairs]
        reference = lengths[0]
        for pair, length in zip(pairs, lengths):
            if abs(length - reference) > reference * GEOMETRY_EQUAL_TOLERANCE:
                raise FigureError(
                    f"等长标注里 {'-'.join(pairs[0])} 长 {reference:.2f}，"
                    f"但 {'-'.join(pair)} 长 {length:.2f}；请按等长条件调整坐标"
                )
        equals.append([list(pair) for pair in pairs])

    return {
        "kind": "geometry",
        "points": {name: [x, y] for name, (x, y) in points.items()},
        "segments": [list(pair) for pair in segments],
        "aux": [list(pair) for pair in aux],
        "circle": circle,
        "angles": angles,
        "rights": rights,
        "equals": equals,
    }


_VALIDATORS = {
    "graph": _validate_graph,
    "numberline": _validate_numberline,
    "bar": _validate_bar,
    "line": _validate_line,
    "pie": _validate_pie,
    "geometry": _validate_geometry,
}


def validate_block(body: str) -> dict:
    """核对单个围栏体的 JSON，返回规整并补采样后的数据；不过抛 FigureError。"""
    if len(body) > MAX_BLOCK_CHARS:
        raise FigureError(f"块超过 {MAX_BLOCK_CHARS} 字")
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise FigureError(f"JSON 解析失败：{exc.msg}") from exc
    if not isinstance(data, dict):
        raise FigureError("块内容须是 JSON 对象")
    kind = data.get("kind")
    validator = _VALIDATORS.get(kind)
    if validator is None:
        raise FigureError(f"kind 须是 {'/'.join(_VALIDATORS)} 之一，现在是 {kind!r}")
    return validator(data)


def clean_answer(text: str) -> tuple[str, list[dict]]:
    """解答清洗：核对全部 gauss-figure 块。

    合法的块重写为单行 JSON（graph 补进采样点），不合法的块整体
    删除；超过 MAX_FIGURES 的多余合法块也删除。返回 (清洗后文本,
    逐块结果)，结果项为 {status: kept/dropped, kind, reason}。
    """
    report: list[dict] = []
    kept = 0

    def replace(match: re.Match) -> str:
        nonlocal kept
        body = match.group("body")
        try:
            data = validate_block(body)
        except FigureError as exc:
            report.append({"status": "dropped", "kind": None, "reason": str(exc)})
            return ""
        except Exception as exc:  # noqa: BLE001 核对模块自身的意外按删除处理
            report.append({"status": "dropped", "kind": None, "reason": f"核对异常：{exc}"})
            return ""
        kept += 1
        if kept > MAX_FIGURES:
            report.append({"status": "dropped", "kind": data["kind"], "reason": "超过图形数量上限"})
            return ""
        report.append({"status": "kept", "kind": data["kind"], "reason": ""})
        return "```gauss-figure\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + "\n```"

    cleaned = FENCE_RE.sub(replace, text)
    # 删块后可能留下连续空行与悬空的「如下图」类引语，压缩连续空行即可
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned, report


def strip_blocks(text: str) -> str:
    """剥掉全部 gauss-figure 块（视频分镜的输入用：图形由分镜自己的体系描述）。"""
    cleaned, _ = clean_answer(text)
    return FENCE_RE.sub("", cleaned).strip()

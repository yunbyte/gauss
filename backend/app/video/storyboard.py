"""分镜脚本：讲题视频的枢纽数据结构与校验。

一份分镜 JSON 描述一道题的完整讲解，旁白(speech)、板书(board)、
教学动作(effect)三层正交。模型只产这份 JSON，不产渲染代码；渲染
端按段独立工作，board 因此采用全量状态——每段 lines 都是该段结束
时画面的完整内容，未变化的行也原样重复，任何一段都可以单独渲染、
单独重试。

校验只拦会破坏合成与渲染的问题：LaTeX 残留（渲染端没有 LaTeX，
一律 Unicode 数学符号）、长度与数量超限（画布宽度与视频时长约束）、
结构错乱（阶段顺序、题型与图形矛盾）。违规逐条收集一次抛出，作为
修复清单回传模型；风格类问题不拦。
"""

from __future__ import annotations

import json
import re

# 题型：方程与不等式 / 函数图像 / 几何 / 统计，渲染模板按题型选择
QUESTION_TYPES = ("equation", "function", "geometry", "stats")
# 讲解阶段：第 1 段读题、中间逐个步骤、末段收尾
PHASE_FIRST, PHASE_STEP, PHASE_LAST = "intro", "step", "conclusion"
# 教学动作：写入新板书 / 强调既有行 / 擦除部分行
EFFECTS = ("write", "highlight", "erase")

SCENE_MIN, SCENE_MAX = 3, 10
TITLE_MAX_LEN = 16
LINE_MAX_COUNT, LINE_MAX_LEN = 8, 26
SPEECH_MAX_LEN = 140
# 全片旁白总量上限：约 60 秒级成片（MeloTTS 语速约每秒 5 字 + 段间停顿）。
# 简单题提示词会引导 3 段、每段一两句话，成片 30 秒上下
TOTAL_SPEECH_MAX = 300
GRAPH_EXPR_MAX_LEN = 40
GRAPH_CURVE_MAX_COUNT = 3
POINT_MAX_COUNT, POINT_LABEL_MAX_LEN = 4, 10
SHAPE_MAX_COUNT, SHAPE_ITEM_MAX_LEN = 6, 16
INTERVAL_MAX_COUNT = 3
STAT_ITEM_MAX_COUNT = 8
STAT_SERIES_MAX_COUNT = 2
STAT_LABEL_MAX_LEN = 8
NL_LABEL_MAX_LEN = 16
# 关键点必须在曲线上的容差（模型给坐标常有舍入）
POINT_ON_CURVE_TOLERANCE = 0.4


class StoryboardError(ValueError):
    """分镜非法。message 是逐条编号的违规清单，供修复循环回传模型。"""


# 渲染与合成端没有 LaTeX，任何反斜杠命令都按残留处理
_LATEX = re.compile(r"\\[A-Za-z]+")
# 模型偶发输出 **加粗**，板书按原文画出会带上星号，剥掉
_MARKDOWN_BOLD = "**"


def normalize_reading(text: str) -> str:
    """旁白读法的确定性兜底：分数强制转成「分母 分之 分子」。

    旁白里残留的斜杠分数或 LaTeX 分号不依赖模型自觉，这里统一
    转换，保证 TTS 读出的顺序是「三分之十五」而不是「十五三分之」。
    """
    text = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\2 分之 \1", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)", r"\2 分之 \1", text)
    return text


def extract_json(text: str) -> dict:
    """从模型输出提取 JSON 对象：剥围栏、掐取花括号、逐候选解析。"""
    stripped = text.strip()
    candidates: list[str] = [stripped]
    fence = re.search(r"```(?:json)?\s*\n(.*?)```", stripped, re.DOTALL)
    if fence:
        candidates.insert(0, fence.group(1).strip())
    brace = re.search(r"\{.*\}", stripped, re.DOTALL)
    if brace:
        candidates.insert(0, brace.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            return data
    raise StoryboardError("输出不是单个 JSON 对象（不要解释文字，不要代码块，只输出 {...}）")


def _clean_str(value) -> str:
    """剥 markdown 加粗记号与首尾空白；None 与非字符串安全转空串。"""
    if not isinstance(value, str):
        if value is None:
            return ""
        value = str(value)
    return value.replace(_MARKDOWN_BOLD, "").strip()


def _finite(value) -> float | None:
    """数字或 None（非有限、布尔、非数字都算 None）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and value not in (float("inf"), float("-inf")) else None


def _validate_graph(raw, no: int, fail) -> dict:
    """函数图像：多曲线（旧版单 expr 形态归一进来）、可选范围与关键点。"""
    # 旧版形态 {"expr":...} 归一为新形态 {"curves":[{"expr":...}]}
    curves_raw = raw.get("curves")
    if curves_raw is None and raw.get("expr") is not None:
        curves_raw = [{"expr": raw.get("expr")}]
    if not isinstance(curves_raw, list) or not (1 <= len(curves_raw) <= GRAPH_CURVE_MAX_COUNT):
        fail(f"figure.curves 须为 1~{GRAPH_CURVE_MAX_COUNT} 条的数组（每条 {{\"expr\":\"y=…\"}}）")
        curves_raw = []
    curves: list[dict] = []
    for item in curves_raw[:GRAPH_CURVE_MAX_COUNT]:
        if not isinstance(item, dict):
            fail(f"figure.curves 元素必须是对象：{item!r}")
            continue
        expr = _clean_str(item.get("expr"))
        if not expr:
            fail("figure.curves 元素缺 expr：须给 y= 开头的表达式")
        elif len(expr) > GRAPH_EXPR_MAX_LEN:
            fail(f"figure.curves 的 expr 超过 {GRAPH_EXPR_MAX_LEN} 字：{expr}")
        elif _LATEX.search(expr):
            fail(f"figure.curves 的 expr 残留 LaTeX 记号：{expr}，用 Unicode 写法（y=2x−1、x²）")
        else:
            try:
                from app.agent.figures import parse_curve

                parse_curve(expr)
            except Exception as exc:  # noqa: BLE001 解析失败原因进修复清单
                fail(f"figure.curves 的 expr 解析不了：{expr}（{exc}）")
        curves.append({"expr": expr})
    if not curves:
        return {"kind": "graph", "curves": [], "points": [], "range": [-8, 8]}

    rng = raw.get("range")
    if rng is None:
        low, high = -8.0, 8.0
    else:
        if not isinstance(rng, list) or len(rng) != 2:
            fail("figure.range 须为 [下限, 上限]")
            low, high = -8.0, 8.0
        else:
            low, high = _finite(rng[0]), _finite(rng[1])
            if low is None or high is None or not (-20 <= low < high <= 20) or high - low < 4:
                fail(f"figure.range 不合法（须 -20≤下限<上限≤20 且跨度≥4）：{rng!r}")
                low, high = -8.0, 8.0

    points_raw = raw.get("points", [])
    if not isinstance(points_raw, list):
        fail("figure.points 必须是数组")
        points_raw = []
    if len(points_raw) > POINT_MAX_COUNT:
        fail(f"figure.points 超过 {POINT_MAX_COUNT} 个（当前 {len(points_raw)} 个）")
    points: list[dict] = []
    from app.agent.figures import FigureError, curve_value

    for point in points_raw[:POINT_MAX_COUNT]:
        if not isinstance(point, dict):
            fail(f"figure.points 元素必须是对象：{point!r}")
            continue
        x, y = _finite(point.get("x")), _finite(point.get("y"))
        if x is None or y is None:
            fail(f"figure.points 元素须含数字 x 与 y：{point!r}")
            continue
        label = _clean_str(point.get("label"))
        if len(label) > POINT_LABEL_MAX_LEN:
            fail(f"figure.points 的 label 超过 {POINT_LABEL_MAX_LEN} 字：{label}")
        # 关键点必须在曲线上：宁缺毋滥，错位的点会误导学生
        if all(curve["expr"] for curve in curves):
            best = float("inf")
            for curve in curves:
                try:
                    best = min(best, abs(curve_value(curve["expr"], x) - y))
                except FigureError:
                    continue
            if best > POINT_ON_CURVE_TOLERANCE:
                fail(
                    f"关键点 ({x:g},{y:g}) 不在曲线上（最近距离 {best:.2f}）："
                    "请给出曲线上真实的坐标，或删掉这个点"
                )
        points.append({"x": x, "y": y, "label": label})
    return {"kind": "graph", "curves": curves, "points": points, "range": [low, high]}


def _validate_numberline(raw, no: int, fail) -> dict:
    """数轴解集：区间端点为数字或 -∞/∞，方向校验。"""
    intervals_raw = raw.get("intervals")
    if not isinstance(intervals_raw, list) or not (1 <= len(intervals_raw) <= INTERVAL_MAX_COUNT):
        fail(f"figure.intervals 须为 1~{INTERVAL_MAX_COUNT} 段的数组")
        intervals_raw = []
    intervals: list[dict] = []
    for item in intervals_raw[:INTERVAL_MAX_COUNT]:
        if not isinstance(item, dict):
            fail(f"figure.intervals 元素必须是对象：{item!r}")
            continue
        from_value = item.get("from")
        to_value = item.get("to")
        neg_inf = from_value in ("-∞", "-inf")
        pos_inf = to_value in ("∞", "inf")
        low = None if neg_inf else _finite(from_value)
        high = None if pos_inf else _finite(to_value)
        if not neg_inf and low is None:
            fail(f"figure.intervals 的 from 须是数字或 \"-∞\"：{from_value!r}")
            continue
        if not pos_inf and high is None:
            fail(f"figure.intervals 的 to 须是数字或 \"∞\"：{to_value!r}")
            continue
        if low is not None and high is not None and low >= high:
            fail(f"figure.intervals 的 from 须小于 to：{item!r}")
            continue
        intervals.append({
            "from": "-∞" if neg_inf else low,
            "to": "∞" if pos_inf else high,
            "from_open": bool(item.get("from_open", True)),
            "to_open": bool(item.get("to_open", True)),
        })
    label = _clean_str(raw.get("label"))[:NL_LABEL_MAX_LEN]
    return {"kind": "numberline", "intervals": intervals, "label": label}


def _string_list(value, limit: int, name: str, fail) -> list[str]:
    if not isinstance(value, list) or not value:
        fail(f"figure.{name} 须为非空字符串数组")
        return []
    items = [item for item in (_clean_str(item) for item in value[:limit]) if item]
    if len(value) > limit:
        fail(f"figure.{name} 超过 {limit} 项（当前 {len(value)} 项）")
    for item in items:
        if len(item) > STAT_LABEL_MAX_LEN:
            fail(f"figure.{name} 的项超过 {STAT_LABEL_MAX_LEN} 字：{item}")
            break
        if _LATEX.search(item):
            fail(f"figure.{name} 残留 LaTeX 记号：{item}")
            break
    return items


def _number_list(value, name: str, fail) -> list[float]:
    if not isinstance(value, list) or not value:
        fail(f"figure.{name} 须为非空数字数组")
        return []
    out = []
    for item in value:
        number = _finite(item)
        if number is None:
            fail(f"figure.{name} 含非数字：{item!r}")
            return []
        out.append(number)
    return out


def _validate_bar(raw, no: int, fail) -> dict:
    categories = _string_list(raw.get("categories"), STAT_ITEM_MAX_COUNT, "categories", fail)
    values = _number_list(raw.get("values"), "values", fail)
    if categories and values and len(values) != len(categories):
        fail(f"figure.values 与 categories 长度不一致（{len(values)} vs {len(categories)}）")
    if any(v < 0 for v in values):
        fail("条形图的数值不能为负")
    return {
        "kind": "bar",
        "title": _clean_str(raw.get("title"))[:TITLE_MAX_LEN],
        "ylabel": _clean_str(raw.get("ylabel"))[:STAT_LABEL_MAX_LEN],
        "categories": categories,
        "values": values if len(values) == len(categories) else [],
    }


def _validate_line_chart(raw, no: int, fail) -> dict:
    xlabels = _string_list(raw.get("xlabels"), STAT_ITEM_MAX_COUNT, "xlabels", fail)
    if not (2 <= len(xlabels) <= STAT_ITEM_MAX_COUNT) and xlabels:
        fail("figure.xlabels 至少 2 项")
    series_raw = raw.get("series")
    if not isinstance(series_raw, list) or not (1 <= len(series_raw) <= STAT_SERIES_MAX_COUNT):
        fail(f"figure.series 须为 1~{STAT_SERIES_MAX_COUNT} 组的数组")
        series_raw = []
    series: list[dict] = []
    for item in series_raw[:STAT_SERIES_MAX_COUNT]:
        if not isinstance(item, dict):
            fail(f"figure.series 元素必须是对象：{item!r}")
            continue
        values = _number_list(item.get("values"), "series.values", fail)
        if xlabels and values and len(values) != len(xlabels):
            fail(f"figure.series.values 与 xlabels 长度不一致（{len(values)} vs {len(xlabels)}）")
        series.append({"name": _clean_str(item.get("name"))[:STAT_LABEL_MAX_LEN], "values": values})
    return {
        "kind": "line",
        "title": _clean_str(raw.get("title"))[:TITLE_MAX_LEN],
        "ylabel": _clean_str(raw.get("ylabel"))[:STAT_LABEL_MAX_LEN],
        "xlabels": xlabels,
        "series": series,
    }


def _validate_pie(raw, no: int, fail) -> dict:
    labels = _string_list(raw.get("labels"), 6, "labels", fail)
    values = _number_list(raw.get("values"), "values", fail)
    if labels and values and len(values) != len(labels):
        fail(f"figure.values 与 labels 长度不一致（{len(values)} vs {len(labels)}）")
    if any(v < 0 for v in values):
        fail("扇形图的数值不能为负")
    if labels and values and sum(values) <= 0:
        fail("扇形图的数值不能全为零")
    return {
        "kind": "pie",
        "title": _clean_str(raw.get("title"))[:TITLE_MAX_LEN],
        "labels": labels,
        "values": values if len(values) == len(labels) else [],
    }


def _validate_shapes(raw, no: int, fail) -> dict:
    items_raw = raw.get("items", [])
    if not isinstance(items_raw, list):
        fail("figure.items 必须是字符串数组")
        items_raw = []
    items = [item for item in (_clean_str(item) for item in items_raw) if item]
    if not items:
        fail("figure.items 为空：shapes 须用短文字列出图形与标注")
    if len(items) > SHAPE_MAX_COUNT:
        fail(f"figure.items 超过 {SHAPE_MAX_COUNT} 项（当前 {len(items)} 项）")
        items = items[:SHAPE_MAX_COUNT]
    for item in items:
        if len(item) > SHAPE_ITEM_MAX_LEN:
            fail(f"图形要素超过 {SHAPE_ITEM_MAX_LEN} 字：{item}")
            break
        if _LATEX.search(item):
            fail(f"图形要素残留 LaTeX 记号：{item}，用 Unicode 写法")
            break
    return {"kind": "shapes", "items": items}


def _validate_geometry_scene(raw, no: int, fail) -> dict:
    """真几何图形：点、连线、辅助虚线与标注，契约与解答配图一致。"""
    from app.agent.figures import validate_block
    import json as _json

    payload = {
        "kind": "geometry",
        "points": raw.get("points"),
        "segments": raw.get("segments"),
        "aux": raw.get("aux", []),
        "circle": raw.get("circle"),
        "angles": raw.get("angles", []),
        "rights": raw.get("rights", []),
        "equals": raw.get("equals", []),
    }
    try:
        data = validate_block(_json.dumps(payload, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001 契约违规原因进修复清单
        fail(str(exc))
        return {"kind": "geometry", "points": {}, "segments": [], "aux": [],
                "angles": [], "rights": [], "equals": []}
    return data


_KIND_VALIDATORS = {
    "graph": _validate_graph,
    "numberline": _validate_numberline,
    "bar": _validate_bar,
    "line": _validate_line_chart,
    "pie": _validate_pie,
    "geometry": _validate_geometry_scene,
    "shapes": _validate_shapes,
}
# 各题型允许的图形种类；geometry 题真图形与文字清单都可（真图形优先），
# equation 只许数轴，function 只许函数图像，stats 只许统计图
_KINDS_BY_TYPE = {
    "equation": ("numberline",),
    "function": ("graph",),
    "geometry": ("geometry", "shapes"),
    "stats": ("bar", "line", "pie"),
}


def _validate_figure(raw, no: int, errors: list[str], question_type: str) -> dict | None:
    """校验图形描述，返回规整后的 figure；缺省或非法返回 None。"""
    def fail(message: str) -> None:
        errors.append(f"段{no}：{message}")

    if raw is None:
        return None
    if not isinstance(raw, dict):
        fail("board.figure 必须是对象")
        return None
    kind = raw.get("kind")
    validator = _KIND_VALIDATORS.get(kind)
    if validator is None:
        fail(f"figure.kind 必须是 {'/'.join(_KIND_VALIDATORS)} 之一，现在是 {kind!r}")
        return None
    allowed = _KINDS_BY_TYPE.get(question_type, ())
    if kind not in allowed:
        fail(f"{question_type} 题的图形只能是 {'/'.join(allowed)}（现在是 {kind}）；题型选错就改 question_type")
        return None
    return validator(raw, no, fail)


def _validate_scene(raw, no: int, total: int, question_type: str) -> tuple[dict, list[str]]:
    """校验单个分镜段，返回 (规整后的段, 违规清单)。"""
    errors: list[str] = []

    def fail(message: str) -> None:
        errors.append(f"段{no}：{message}")

    if not isinstance(raw, dict):
        fail("scene 必须是 JSON 对象")
        return {}, errors

    # 阶段由位置唯一决定：读题一段、收尾一段、中间全是步骤
    phase = raw.get("phase")
    expected = PHASE_FIRST if no == 1 else (PHASE_LAST if no == total else PHASE_STEP)
    if phase != expected:
        fail(f"phase 应为 {expected}，现在是 {phase!r}（第 1 段 intro、中间全 step、末段 conclusion）")
        phase = expected

    effect = raw.get("effect")
    if effect not in EFFECTS:
        fail(f"effect 必须是 {'/'.join(EFFECTS)} 之一，现在是 {effect!r}")
        effect = "write"

    speech = _clean_str(raw.get("speech"))
    speech = re.sub(r"\s*\n\s*", " ", normalize_reading(speech))
    if not speech:
        fail("speech 缺失或为空：每段都要有旁白")
    elif len(speech) > SPEECH_MAX_LEN:
        fail(f"speech 超过 {SPEECH_MAX_LEN} 字（当前 {len(speech)} 字），精简这段旁白或拆成两段")
    latex = _LATEX.search(speech)
    if latex:
        fail(f"speech 残留 LaTeX 记号 {latex.group(0)!r}，改成中文读法（分数读「几 分之 几」、≤ 读小于等于）")

    board = raw.get("board")
    if not isinstance(board, dict):
        fail("board 缺失或不是对象（lines/highlight/figure 都在 board 里）")
        board = {}

    lines_raw = board.get("lines", [])
    if not isinstance(lines_raw, list):
        fail("board.lines 必须是字符串数组")
        lines_raw = []
    lines = [line for line in (_clean_str(line) for line in lines_raw) if line]
    if not lines:
        fail("board.lines 为空：lines 是该段结束时画面的完整内容，至少一行（未变化的行也要原样重复）")
    if len(lines) > LINE_MAX_COUNT:
        fail(f"board.lines 超过 {LINE_MAX_COUNT} 行（当前 {len(lines)} 行），删次要行或拆段")
    for line in lines:
        if len(line) > LINE_MAX_LEN:
            fail(f"板书行超过 {LINE_MAX_LEN} 字，一行只写一个式子或一句话：{line}")
            break
    for line in lines:
        latex = _LATEX.search(line)
        if latex:
            fail(f"板书行残留 LaTeX 记号 {latex.group(0)!r}：{line}，用 Unicode 符号（x²、√2、≤、∠）")
            break

    highlight_raw = board.get("highlight", [])
    if not isinstance(highlight_raw, list):
        fail("board.highlight 必须是行号数组")
        highlight_raw = []
    highlight: list[int] = []
    for item in highlight_raw:
        if isinstance(item, bool) or not isinstance(item, int):
            fail(f"board.highlight 元素必须是行号整数，现在是 {item!r}")
            continue
        if not 1 <= item <= len(lines):
            fail(f"board.highlight 行号 {item} 越界（本段共 {len(lines)} 行）")
            continue
        highlight.append(item)
    if effect == "highlight" and not highlight:
        fail("effect=highlight 但没有给 board.highlight 行号")

    # figure 应写在 board 里面；写在 board 外面（与 board 平级）时位置不影响内容，
    # 同样采用
    raw_figure = board.get("figure")
    if raw_figure is None:
        raw_figure = raw.get("figure")
    figure = _validate_figure(raw_figure, no, errors, question_type)
    scene = {
        "phase": phase,
        "effect": effect,
        "speech": speech,
        "lines": lines,
        "highlight": highlight,
        "figure": figure,
    }
    return scene, errors


def validate_storyboard(data) -> dict:
    """校验并规整分镜 JSON，返回渲染与合成直接可用的结构。

    规整动作：剥加粗记号、旁白内换行折成空格、斜杠分数转中文读法、
    写在 board 外面的 figure 收进 board。全部违规一次收集后以编号清单
    抛出 StoryboardError。
    """
    if not isinstance(data, dict):
        raise StoryboardError("分镜顶层必须是 JSON 对象")
    errors: list[str] = []

    question_type = data.get("question_type")
    if question_type not in QUESTION_TYPES:
        errors.append(f"question_type 必须是 {'/'.join(QUESTION_TYPES)} 之一，现在是 {question_type!r}")
        question_type = "equation"

    title = _clean_str(data.get("title"))
    if not title:
        errors.append("title 缺失或为空")
    elif len(title) > TITLE_MAX_LEN:
        errors.append(f"title 超过 {TITLE_MAX_LEN} 字（当前 {len(title)} 字）：{title}")
    if _LATEX.search(title):
        errors.append(f"title 残留 LaTeX 记号：{title}，改用纯文字")

    raw_scenes = data.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise StoryboardError("scenes 缺失或不是非空数组")
    if not SCENE_MIN <= len(raw_scenes) <= SCENE_MAX:
        errors.append(f"scenes 应有 {SCENE_MIN}~{SCENE_MAX} 段，现在是 {len(raw_scenes)} 段")

    scenes: list[dict] = []
    for no, raw in enumerate(raw_scenes, 1):
        scene, scene_errors = _validate_scene(raw, no, len(raw_scenes), question_type)
        errors.extend(scene_errors)
        scenes.append(scene)

    # 全片旁白总量直接决定成片时长（音频时钟）：超过上限的讲解词打回
    # 精简。附上各段字数清单，修复轮的模型才能精准知道哪段超了多少
    per_scene = "/".join(str(len(scene["speech"])) for scene in scenes)
    total_speech = sum(len(scene["speech"]) for scene in scenes)
    if total_speech > TOTAL_SPEECH_MAX:
        errors.append(
            f"全片旁白共 {total_speech} 字（各段：{per_scene}），"
            f"超过 {TOTAL_SPEECH_MAX} 字（约 60 秒级成片上限）；"
            "把每段旁白压缩到 45 字以内（全片目标 260 字，留出余量），"
            "先删复述板书与客套话，每段保留核心步骤一两句话，简单题减少段数"
        )

    # 题型与图形的一致性：各题型至少一段带自己的图形（equation 的数轴
    # 可选——不是每个方程都要画解集）；种类错位已在逐段校验时报告
    required_kinds = {
        "function": ("graph", 'function 题至少要有一段带 {"kind":"graph"} 的函数图像'),
        "geometry": (("geometry", "shapes"), 'geometry 题至少要有一段带 {"kind":"geometry"} 真图形或 {"kind":"shapes"} 要素清单'),
        "stats": (("bar", "line", "pie"), "stats 题至少要有一段带条形/折线/扇形图（bar/line/pie）"),
    }
    requirement = required_kinds.get(question_type)
    if requirement:
        kinds, message = requirement
        wanted = kinds if isinstance(kinds, tuple) else (kinds,)
        if not any(
            scene["figure"] and scene["figure"]["kind"] in wanted for scene in scenes
        ):
            errors.append(message)

    if errors:
        listing = "\n".join(f"{i}. {item}" for i, item in enumerate(errors, 1))
        raise StoryboardError(f"分镜校验未通过，共 {len(errors)} 处：\n{listing}")
    return {"question_type": question_type, "title": title, "scenes": scenes}

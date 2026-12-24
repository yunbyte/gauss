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

# 题型：方程与不等式 / 函数图像 / 几何，渲染模板按题型选择
QUESTION_TYPES = ("equation", "function", "geometry")
# 讲解阶段：第 1 段读题、中间逐个步骤、末段收尾
PHASE_FIRST, PHASE_STEP, PHASE_LAST = "intro", "step", "conclusion"
# 教学动作：写入新板书 / 强调既有行 / 擦除部分行
EFFECTS = ("write", "highlight", "erase")

SCENE_MIN, SCENE_MAX = 4, 10
TITLE_MAX_LEN = 16
LINE_MAX_COUNT, LINE_MAX_LEN = 8, 26
SPEECH_MAX_LEN = 140
GRAPH_EXPR_MAX_LEN = 24
POINT_MAX_COUNT, POINT_LABEL_MAX_LEN = 4, 10
SHAPE_MAX_COUNT, SHAPE_ITEM_MAX_LEN = 6, 16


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


def _validate_figure(raw, no: int, errors: list[str]) -> dict | None:
    """校验图形描述，返回规整后的 figure；缺省或非法返回 None。"""
    def fail(message: str) -> None:
        errors.append(f"段{no}：{message}")

    if raw is None:
        return None
    if not isinstance(raw, dict):
        fail("board.figure 必须是对象")
        return None
    kind = raw.get("kind")
    if kind == "graph":
        expr = _clean_str(raw.get("expr"))
        if not expr:
            fail("figure.expr 缺失：graph 须给函数表达式（y= 开头）")
        elif len(expr) > GRAPH_EXPR_MAX_LEN:
            fail(f"figure.expr 超过 {GRAPH_EXPR_MAX_LEN} 字：{expr}")
        if _LATEX.search(expr):
            fail(f"figure.expr 残留 LaTeX 记号：{expr}，用 Unicode 写法（y=2x−1）")
        points_raw = raw.get("points", [])
        if not isinstance(points_raw, list):
            fail("figure.points 必须是数组")
            points_raw = []
        if len(points_raw) > POINT_MAX_COUNT:
            fail(f"figure.points 超过 {POINT_MAX_COUNT} 个（当前 {len(points_raw)} 个）")
        points: list[dict] = []
        for point in points_raw[:POINT_MAX_COUNT]:
            if not isinstance(point, dict):
                fail(f"figure.points 元素必须是对象：{point!r}")
                continue
            x, y = point.get("x"), point.get("y")
            if isinstance(x, bool) or isinstance(y, bool) or not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                fail(f"figure.points 元素须含数字 x 与 y：{point!r}")
                continue
            label = _clean_str(point.get("label"))
            if len(label) > POINT_LABEL_MAX_LEN:
                fail(f"figure.points 的 label 超过 {POINT_LABEL_MAX_LEN} 字：{label}")
            points.append({"x": x, "y": y, "label": label})
        return {"kind": "graph", "expr": expr, "points": points}
    if kind == "shapes":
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
    fail(f"figure.kind 必须是 graph/shapes，现在是 {kind!r}")
    return None


def _validate_scene(raw, no: int, total: int) -> tuple[dict, list[str]]:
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
    figure = _validate_figure(raw_figure, no, errors)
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
        scene, scene_errors = _validate_scene(raw, no, len(raw_scenes))
        errors.extend(scene_errors)
        scenes.append(scene)

    # 题型与图形的一致性：渲染模板按题型选择，图形错位说明题型选错
    if question_type == "equation":
        offenders = [no for no, scene in enumerate(scenes, 1) if scene["figure"]]
        if offenders:
            errors.append(
                f"equation 题不允许带 figure（段 {','.join(map(str, offenders))}）；"
                "figure 仅 function/geometry 题使用"
            )
    elif question_type == "function":
        if not any(scene["figure"] and scene["figure"]["kind"] == "graph" for scene in scenes):
            errors.append('function 题至少要有一段带 {"kind":"graph"} 的函数图像')
    else:
        if not any(scene["figure"] and scene["figure"]["kind"] == "shapes" for scene in scenes):
            errors.append('geometry 题至少要有一段带 {"kind":"shapes"} 的图形要素')

    if errors:
        listing = "\n".join(f"{i}. {item}" for i, item in enumerate(errors, 1))
        raise StoryboardError(f"分镜校验未通过，共 {len(errors)} 处：\n{listing}")
    return {"question_type": question_type, "title": title, "scenes": scenes}

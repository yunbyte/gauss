"""分镜结构与校验测试。"""

import pytest

from app.video.storyboard import (
    StoryboardError,
    extract_json,
    validate_storyboard,
)


def _base_storyboard(question_type: str = "equation", figure: dict | None = None) -> dict:
    """一份合法的四段分镜；figure 非空时插进第二段（step）。"""
    scenes = [
        {
            "phase": "intro",
            "effect": "write",
            "speech": "我们先看题目，解方程 2x + 3 = 11。",
            "board": {"lines": ["解方程：2x + 3 = 11"]},
        },
        {
            "phase": "step",
            "effect": "write",
            "speech": "两边同时减 3，得到 2x = 8。",
            "board": {"lines": ["解方程：2x + 3 = 11", "两边减 3：2x = 8"]},
        },
        {
            "phase": "step",
            "effect": "highlight",
            "speech": "两边同时除以 2，解得 x = 4。",
            "board": {
                "lines": ["解方程：2x + 3 = 11", "两边减 3：2x = 8", "两边除以 2：x = 4"],
                "highlight": [3],
            },
        },
        {
            "phase": "conclusion",
            "effect": "write",
            "speech": "所以方程的解是 x = 4。",
            "board": {"lines": ["解方程：2x + 3 = 11", "解：x = 4"]},
        },
    ]
    if figure is not None:
        scenes[1]["board"]["figure"] = figure
    return {"question_type": question_type, "title": "一元一次方程", "scenes": scenes}


def test_valid_storyboard_normalized():
    result = validate_storyboard(_base_storyboard())
    assert result["question_type"] == "equation"
    assert [scene["phase"] for scene in result["scenes"]] == ["intro", "step", "step", "conclusion"]
    # 规整：加粗记号剥掉、行号保留
    assert result["scenes"][2]["highlight"] == [3]


def test_valid_function_and_geometry():
    graph = {"kind": "graph", "expr": "y=x²-2x-3", "points": [{"x": 1, "y": -4, "label": "顶点"}]}
    result = validate_storyboard(_base_storyboard("function", graph))
    assert result["scenes"][1]["figure"]["kind"] == "graph"
    assert result["scenes"][1]["figure"]["points"][0]["label"] == "顶点"

    shapes = {"kind": "shapes", "items": ["三角形ABC", "AB=5", "高AD"]}
    result = validate_storyboard(_base_storyboard("geometry", shapes))
    assert result["scenes"][1]["figure"]["kind"] == "shapes"


def test_speech_reading_normalized():
    """旁白里的分数确定转成「分母 分之 分子」，markdown 加粗剥掉。"""
    storyboard = _base_storyboard()
    storyboard["scenes"][0]["speech"] = "先看 **2/3**，再列式。"
    result = validate_storyboard(storyboard)
    assert "3 分之 2" in result["scenes"][0]["speech"]
    assert "**" not in result["scenes"][0]["speech"]

    # LaTeX 分数同样被读法转换收编，不算违规
    storyboard["scenes"][0]["speech"] = "看到 \\frac{1}{2} 的时候。"
    result = validate_storyboard(storyboard)
    assert "2 分之 1" in result["scenes"][0]["speech"]


def test_latex_residue_rejected():
    storyboard = _base_storyboard()
    storyboard["scenes"][0]["speech"] = "看到 \\sqrt{2} 的时候。"
    storyboard["scenes"][1]["board"]["lines"] = ["\\sqrt{2} 代入", "x = 8"]
    storyboard["title"] = "带 \\pi 的题"
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    message = str(excinfo.value)
    assert "段1" in message and "sqrt" in message
    assert "段2" in message and "sqrt" in message
    assert "title" in message and "pi" in message


def test_limits_rejected():
    storyboard = _base_storyboard()
    storyboard["title"] = "一" * 17
    storyboard["scenes"][0]["speech"] = "长" * 141
    storyboard["scenes"][1]["board"]["lines"] = [f"行{i}" for i in range(1, 10)]
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    message = str(excinfo.value)
    assert "title 超过" in message
    assert "speech 超过" in message
    assert "超过 8 行" in message


def test_scene_count_and_phase_structure():
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard({"question_type": "equation", "title": "t", "scenes": []})
    assert "scenes" in str(excinfo.value)

    storyboard = _base_storyboard()
    storyboard["scenes"][0]["phase"] = "step"
    storyboard["scenes"][-1]["phase"] = "step"
    storyboard["scenes"][1]["phase"] = "intro"
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    message = str(excinfo.value)
    assert "段1" in message and "intro" in message
    assert "段2" in message
    assert "段4" in message and "conclusion" in message


def test_three_scene_simple_storyboard_allowed():
    """很简单直观的题允许 3 段最简分镜。"""
    storyboard = {
        "question_type": "equation",
        "title": "一元一次方程",
        "scenes": [
            {"phase": "intro", "effect": "write", "speech": "解方程 2x+3=11。", "board": {"lines": ["解方程：2x+3=11"]}},
            {"phase": "step", "effect": "write", "speech": "移项得 2x=8，解得 x=4。", "board": {"lines": ["解方程：2x+3=11", "解：x=4"]}},
            {"phase": "conclusion", "effect": "write", "speech": "答案是 x=4。", "board": {"lines": ["解：x=4"]}},
        ],
    }
    result = validate_storyboard(storyboard)
    assert [scene["phase"] for scene in result["scenes"]] == ["intro", "step", "conclusion"]


def test_total_speech_cap():
    """全片旁白超过 270 字打回精简（约 60 秒成片上限）。"""
    storyboard = _base_storyboard()
    long_speech = "这是一段用来撑字数的旁白，" * 12  # 156 字
    for scene in storyboard["scenes"]:
        scene["speech"] = long_speech
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    message = str(excinfo.value)
    assert "300" in message and "精简" in message


def test_type_figure_consistency():
    equation = _base_storyboard("equation", {"kind": "graph", "expr": "y=2x", "points": []})
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(equation)
    assert "只能是 numberline" in str(excinfo.value)

    plain = _base_storyboard("function")
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(plain)
    assert "function 题至少" in str(excinfo.value)

    plain = _base_storyboard("geometry")
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(plain)
    assert "geometry 题至少" in str(excinfo.value)

    plain = _base_storyboard("stats")
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(plain)
    assert "stats 题至少" in str(excinfo.value)


def test_equation_numberline_allowed_and_stats_pie():
    """equation 允许数轴解集；stats 带扇形图通过。"""
    storyboard = _base_storyboard(
        "equation",
        {"kind": "numberline", "intervals": [{"from": 4, "to": "∞", "from_open": True}]},
    )
    result = validate_storyboard(storyboard)
    assert result["scenes"][1]["figure"]["intervals"][0]["from"] == 4

    scenes = _base_storyboard("stats")["scenes"]
    scenes[1]["board"]["figure"] = {"kind": "pie", "labels": ["甲", "乙"], "values": [3, 2]}
    result = validate_storyboard({"question_type": "stats", "title": "支出占比", "scenes": scenes})
    assert result["scenes"][1]["figure"]["kind"] == "pie"


def test_graph_curves_and_point_on_curve():
    """graph 多曲线形态；关键点不在曲线上报错进修复清单。"""
    storyboard = _base_storyboard(
        "function",
        {
            "kind": "graph",
            "curves": [{"expr": "y=x²-4x+3"}, {"expr": "y=-x+1"}],
            "points": [{"x": 2, "y": -1, "label": "顶点"}],
            "range": [-6, 6],
        },
    )
    result = validate_storyboard(storyboard)
    figure = result["scenes"][1]["figure"]
    assert [c["expr"] for c in figure["curves"]] == ["y=x²-4x+3", "y=-x+1"]
    assert figure["range"] == [-6.0, 6.0]

    # 旧版单 expr 形态归一为 curves
    legacy = _base_storyboard("function", {"kind": "graph", "expr": "y=2x", "points": []})
    legacy_result = validate_storyboard(legacy)
    assert legacy_result["scenes"][1]["figure"]["curves"] == [{"expr": "y=2x"}]

    # 点不在曲线上（y=x² 在 x=1 处 y=1，给 y=5）
    off_curve = _base_storyboard(
        "function",
        {"kind": "graph", "curves": [{"expr": "y=x²"}], "points": [{"x": 1, "y": 5, "label": "交点"}]},
    )
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(off_curve)
    assert "不在曲线上" in str(excinfo.value)


def test_numberline_and_stats_validation_rejects():
    bad = [
        ("数轴 from>=to", "equation",
         {"kind": "numberline", "intervals": [{"from": 3, "to": 1}]}, "须小于 to"),
        ("数轴 from 正无穷", "equation",
         {"kind": "numberline", "intervals": [{"from": "∞", "to": 2}]}, "from 须是数字"),
        ("条形负值", "stats",
         {"kind": "bar", "categories": ["甲"], "values": [-1]}, "不能为负"),
        ("扇形全零", "stats",
         {"kind": "pie", "labels": ["甲", "乙"], "values": [0, 0]}, "不能全为零"),
        ("折线长度不齐", "stats",
         {"kind": "line", "xlabels": ["一", "二", "三"], "series": [{"values": [1, 2]}]}, "长度不一致"),
        ("function 带条形图", "function",
         {"kind": "bar", "categories": ["甲"], "values": [1]}, "只能是 graph"),
    ]
    for name, question_type, figure, expected in bad:
        storyboard = _base_storyboard(question_type, figure)
        if question_type == "function":
            # function 还须有至少一段 graph，先给第三段补上再让第二段犯错
            storyboard["scenes"][2]["board"]["figure"] = {"kind": "graph", "curves": [{"expr": "y=x"}]}
        with pytest.raises(StoryboardError) as excinfo:
            validate_storyboard(storyboard)
        assert expected in str(excinfo.value), name


def test_figure_outside_board_accepted():
    """figure 写在 board 外面（与 board 平级）时同样采用：位置不影响内容。"""
    shapes = {"kind": "shapes", "items": ["三角形ABC"]}
    storyboard = _base_storyboard("geometry")
    for scene in storyboard["scenes"][1:]:
        scene["figure"] = dict(shapes)
    result = validate_storyboard(storyboard)
    assert result["scenes"][1]["figure"] == shapes

    # 两处都写了以 board 里的为准
    storyboard["scenes"][1]["board"]["figure"] = {"kind": "shapes", "items": ["高AD"]}
    assert validate_storyboard(storyboard)["scenes"][1]["figure"]["items"] == ["高AD"]

    # equation 题写在 board 外面的 graph 同样按题型矩阵拒绝
    equation = _base_storyboard("equation")
    equation["scenes"][1]["figure"] = {"kind": "graph", "expr": "y=2x", "points": []}
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(equation)
    assert "只能是 numberline" in str(excinfo.value)


def test_highlight_rules():
    storyboard = _base_storyboard()
    storyboard["scenes"][2]["board"]["highlight"] = [9]
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    assert "越界" in str(excinfo.value)

    storyboard = _base_storyboard()
    storyboard["scenes"][2]["effect"] = "highlight"
    del storyboard["scenes"][2]["board"]["highlight"]
    with pytest.raises(StoryboardError) as excinfo:
        validate_storyboard(storyboard)
    assert "effect=highlight" in str(excinfo.value)


def test_extract_json_variants():
    raw = '{"question_type": "equation", "title": "t", "scenes": []}'
    assert extract_json(raw) == extract_json(f"```json\n{raw}\n```") == extract_json(f"结果如下：\n{raw}\n以上")
    with pytest.raises(StoryboardError):
        extract_json("这不是 JSON")
    with pytest.raises(StoryboardError):
        extract_json("[1, 2, 3]")

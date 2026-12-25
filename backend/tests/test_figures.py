"""图形块核对测试：五种图型的合法与非法样例、清洗行为、solver 集成。"""

import asyncio
import json

from app.agent.figures import FigureError, clean_answer, strip_blocks, validate_block

GRAPH_GOOD = (
    '{"kind":"graph","curves":[{"expr":"y=x²-4x+3"}],'
    '"points":[{"x":2,"y":-1,"label":"顶点"},{"x":1,"y":0,"label":"交点"}]}'
)


def test_graph_valid_and_annotated():
    data = validate_block(GRAPH_GOOD)
    assert data["kind"] == "graph"
    assert data["points"][0]["label"] == "顶点"
    segments = data["curves"][0]["segments"]
    assert segments and min(len(seg) for seg in segments) >= 2
    # 顶点采样点与给出的关键点重合（y=-1 在 x=2 处）
    flat = [p for seg in segments for p in seg]
    assert any(abs(p[0] - 2) < 0.05 and abs(p[1] + 1) < 0.05 for p in flat)


def test_graph_rejects():
    cases = [
        ("点不在曲线上", '{"kind":"graph","curves":[{"expr":"y=x²"}],"points":[{"x":1,"y":5}]}'),
        ("未知函数", '{"kind":"graph","curves":[{"expr":"y=log(x)"}]}'),
        ("别的变量", '{"kind":"graph","curves":[{"expr":"y=a*x"}]}'),
        ("缺 expr", '{"kind":"graph","curves":[{}]}'),
        ("range 倒序", '{"kind":"graph","curves":[{"expr":"y=x"}],"range":[5,-5]}'),
        ("点超量", '{"kind":"graph","curves":[{"expr":"y=x"}],"points":'
                  '[{"x":1,"y":1},{"x":2,"y":2},{"x":3,"y":3},{"x":4,"y":4},{"x":5,"y":5}]}'),
        ("LaTeX 记号", '{"kind":"graph","curves":[{"expr":"y=\\\\frac{1}{x}"}]}'),
    ]
    for name, body in cases:
        try:
            validate_block(body)
            raise AssertionError(f"应当拒绝：{name}")
        except FigureError:
            pass


def test_numberline_valid_and_rejects():
    data = validate_block(
        '{"kind":"numberline","intervals":[{"from":-2,"to":"∞","from_open":true,"to_open":false}],"label":"解集"}'
    )
    assert data["intervals"][0]["from"] == -2 and data["intervals"][0]["to"] == "∞"
    assert data["intervals"][0]["to_open"] is False
    for name, body in [
        ("from>=to", '{"kind":"numberline","intervals":[{"from":3,"to":1}]}'),
        ("from 用正无穷", '{"kind":"numberline","intervals":[{"from":"∞","to":2}]}'),
        ("空 intervals", '{"kind":"numberline","intervals":[]}'),
        ("端点非数字", '{"kind":"numberline","intervals":[{"from":"a","to":2}]}'),
    ]:
        try:
            validate_block(body)
            raise AssertionError(f"应当拒绝：{name}")
        except FigureError:
            pass


def test_stats_kinds():
    bar = validate_block('{"kind":"bar","categories":["甲","乙"],"values":[3,5],"ylabel":"人数"}')
    assert bar["values"] == [3.0, 5.0]
    line = validate_block('{"kind":"line","xlabels":["一","二","三"],"series":[{"name":"气温","values":[1,2,3]}]}')
    assert line["series"][0]["values"] == [1.0, 2.0, 3.0]
    pie = validate_block('{"kind":"pie","labels":["甲","乙"],"values":[1,1]}')
    assert pie["values"] == [1.0, 1.0]
    for name, body in [
        ("条形负值", '{"kind":"bar","categories":["甲"],"values":[-1]}'),
        ("条形长度不齐", '{"kind":"bar","categories":["甲","乙"],"values":[1]}'),
        ("扇形全零", '{"kind":"pie","labels":["甲","乙"],"values":[0,0]}'),
        ("折线 series 超量", '{"kind":"line","xlabels":["一","二"],'
                           '"series":[{"values":[1,2]},{"values":[1,2]},{"values":[1,2]},{"values":[1,2]}]}'),
    ]:
        try:
            validate_block(body)
            raise AssertionError(f"应当拒绝：{name}")
        except FigureError:
            pass


def test_clean_answer_keeps_valid_drops_invalid():
    text = (
        "前文。\n\n```gauss-figure\n" + GRAPH_GOOD + "\n```\n\n中文段落。\n\n"
        "```gauss-figure\n{\"kind\":\"graph\",\"curves\":[{\"expr\":\"y=log(x)\"}]}\n```\n\n后文。"
    )
    cleaned, report = clean_answer(text)
    assert len(report) == 2 and report[0]["status"] == "kept" and report[1]["status"] == "dropped"
    assert "前文" in cleaned and "后文" in cleaned
    assert "log" not in cleaned
    # 合法块被重写为带采样的单行 JSON
    body = cleaned.split("```gauss-figure\n")[1].split("\n```")[0]
    data = json.loads(body)
    assert data["curves"][0]["segments"]
    assert "\n" not in body


def test_clean_answer_caps_two_figures():
    block = "```gauss-figure\n{\"kind\":\"numberline\",\"intervals\":[{\"from\":0,\"to\":1}]}\n```"
    text = f"A\n\n{block}\n\nB\n\n{block}\n\nC\n\n{block}"
    cleaned, report = clean_answer(text)
    assert sum(1 for item in report if item["status"] == "kept") == 2
    assert sum(1 for item in report if item["status"] == "dropped") == 1
    assert cleaned.count("gauss-figure") == 2


def test_clean_answer_no_blocks():
    cleaned, report = clean_answer("没有图形块的普通解答。")
    assert cleaned == "没有图形块的普通解答。" and report == []


def test_strip_blocks():
    text = "讲解\n\n```gauss-figure\n{\"kind\":\"pie\",\"labels\":[\"甲\",\"乙\"],\"values\":[1,2]}\n```\n\n结尾"
    assert "gauss-figure" not in strip_blocks(text) and "讲解" in strip_blocks(text) and "结尾" in strip_blocks(text)


def test_solver_cleans_answer(monkeypatch):
    """solver 落库的解答是清洗后的：非法块删除，合法块带采样。"""
    from test_agent_loop import FakeClient, content_chunk

    from app.store import db

    answer = (
        "## 步骤\n\n配方得 y=(x-2)²-1。\n\n```gauss-figure\n"
        '{"kind":"graph","curves":[{"expr":"y=x²-4x+3"}],"points":[{"x":2,"y":-1,"label":"顶点"}]}\n```\n\n'
        "## 答案\n\n顶点 (2,-1)。\n\n```gauss-figure\n{\"kind\":\"bad\"}\n```"
    )
    model_client = FakeClient([[content_chunk(answer)]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (model_client, "m"))
    events = asyncio.run(
        _collect_stream("画 y=x²-4x+3 的图象并求顶点坐标")
    )
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False


async def _collect_stream(question: str):
    from app.agent.solver import solve_stream

    return [ev async for ev in solve_stream(question, None, None, None)]


def test_solver_stores_cleaned_answer(monkeypatch):
    from test_agent_loop import FakeClient, content_chunk

    from app.store import db

    question = "画抛物线 y=x²-4x+3 的图象并求顶点坐标"
    answer = (
        "## 答案\n\n顶点 (2,-1)。\n\n```gauss-figure\n"
        '{"kind":"graph","curves":[{"expr":"y=x²-4x+3"}],"points":[{"x":2,"y":-1,"label":"顶点"}]}\n```\n\n'
        "```gauss-figure\n{\"kind\":\"bad\"}\n```"
    )
    model_client = FakeClient([[content_chunk(answer)]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (model_client, "m"))
    asyncio.run(_collect_stream(question))
    # 题库缓存里的解答是清洗后的版本：合法块带采样、非法块消失
    import hashlib

    from app.store.similarity import question_key

    key = question_key(question, "", "test-model")
    stored = db.get_solution(key)
    assert stored is not None
    assert "segments" in stored["answer"]
    assert '"kind":"bad"' not in stored["answer"]
    assert "顶点 (2,-1)" in stored["answer"]

# ---------- 几何示意图 ----------

GEOMETRY_GOOD = json.dumps({
    "kind": "geometry",
    "points": {"A": [0, 0], "B": [4, 0], "C": [2, 3.46], "D": [2, 0]},
    "segments": [["A", "B"], ["B", "C"], ["C", "A"], ["C", "D"]],
    "aux": [["C", "D"]],
    "rights": [{"at": "D", "to1": "A", "to2": "C"}],
    "equals": [[["A", "D"], ["D", "B"]]],
    "angles": [{"at": "B", "to1": "A", "to2": "C", "text": "60°"}],
}, ensure_ascii=False)


def test_geometry_valid():
    data = validate_block(GEOMETRY_GOOD)
    assert data["kind"] == "geometry"
    assert len(data["segments"]) == 4 and len(data["aux"]) == 1
    # 等腰三角形 AD=DB：等长标注通过核对
    assert data["equals"][0] == [["A", "D"], ["D", "B"]]


def test_geometry_rejects():
    base = json.loads(GEOMETRY_GOOD)
    cases = [
        ("角标数值与几何不符", {**base, "angles": [{"at": "D", "to1": "A", "to2": "B", "text": "60°"}]}),
        ("直角标在非直角处", {**base, "rights": [{"at": "A", "to1": "B", "to2": "C"}]}),
        ("等长标注不符", {**base, "equals": [[["A", "D"], ["A", "B"]]]}),
        ("引用未定义点", {**base, "segments": [["A", "B"], ["B", "C"], ["C", "E"]]}),
        ("坐标超出画面", {**base, "points": {**base["points"], "C": [2, 9]}}),
        ("少于三个点", {"kind": "geometry", "points": {"A": [0, 0], "B": [1, 1]}, "segments": [["A", "B"]]}),
        ("端点相同", {**base, "segments": [["A", "B"], ["B", "C"], ["C", "C"]]}),
    ]
    for name, body in cases:
        try:
            validate_block(json.dumps(body, ensure_ascii=False))
            raise AssertionError(f"应当拒绝：{name}")
        except FigureError:
            pass


def test_clean_answer_keeps_geometry():
    text = "先作底边上的高。\n\n```gauss-figure\n" + GEOMETRY_GOOD + "\n```\n\n三线合一。"
    cleaned, report = clean_answer(text)
    assert report == [{"status": "kept", "kind": "geometry", "reason": ""}]
    assert "三线合一" in cleaned and "先作底边上的高" in cleaned

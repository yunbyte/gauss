"""题库复用与缓存的测试：OCR 哈希缓存、精确复用、few-shot 注入、
回写、追问跳过、会话删除级联清理。"""

import asyncio

from fastapi.testclient import TestClient

from app.agent.solver import solve_stream
from app.ocr import engine as ocr_engine
from app.main import app
from app.store import db
from app.store.similarity import question_key, similarity

client = TestClient(app)

ANSWER = "## 思路\n直接移项。\n\n## 步骤\n两边减 1，得 $x = 1$。\n\n## 答案\n$x = 1$"
QUESTION = "解方程 x + 1 = 2"
# 合成配置里默认别名的真实模型名，见 conftest.py
MODEL = "test-model"


async def collect(stream):
    return [ev async for ev in stream]


def test_similarity_and_key():
    assert question_key("解方程 x+1=2", "", MODEL) == question_key("解方程 x+1=2 ", "", MODEL)
    assert question_key("题目A", "", MODEL) != question_key("题目B", "", MODEL)
    # 模型名进键：同一道题在不同模型下是两个条目
    assert question_key("题目A", "", "模型甲") != question_key("题目A", "", "模型乙")
    near = similarity("解方程 2x+3=11，求 x", "解方程 2x+3=11")
    assert 0.75 <= near < 0.92
    assert similarity("解一元二次方程", "今天天气很好") < 0.3


def test_ocr_cache_hits_engine_once(monkeypatch):
    calls = {"n": 0}

    def fake_sync(image_bytes):
        calls["n"] += 1
        return "识别文本"

    monkeypatch.setattr(ocr_engine, "_recognize_sync", fake_sync)
    image = b"same-image-bytes"
    first = asyncio.run(ocr_engine.recognize(image))
    second = asyncio.run(ocr_engine.recognize(image))
    assert calls["n"] == 1
    assert first == second == "识别文本"


def test_exact_reuse_skips_model(monkeypatch):
    """精确命中：重放缓存解答，全程不调模型。"""
    db.put_solution(question_key(QUESTION, "", MODEL), QUESTION, ANSWER, MODEL)

    def forbidden(*args, **kwargs):
        raise AssertionError("精确命中后不应调用模型")

    monkeypatch.setattr("app.agent.solver.get_client", forbidden)
    events = asyncio.run(collect(solve_stream(QUESTION, None, None, None)))
    assert any(
        ev["event"] == "stage" and ev["data"].get("label") == "题库命中，直接返回" for ev in events
    )
    text = "".join(ev["data"]["text"] for ev in events if ev["event"] == "delta")
    assert text == ANSWER
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is True


def test_reuse_is_per_model(monkeypatch):
    """换模型提问不重放别的模型的解答：各模型的解答各存各的。"""
    from test_agent_loop import FakeClient, content_chunk

    db.put_solution(question_key(QUESTION, "", "模型甲"), QUESTION, ANSWER, "模型甲")

    def client_for(alias=None):
        return FakeClient([[content_chunk("## 答案\n$x = 9$")]]), alias

    monkeypatch.setattr("app.agent.solver.get_client", client_for)
    events = asyncio.run(collect(solve_stream(QUESTION, None, "模型乙", None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False
    assert done["data"]["model"] == "模型乙"
    # 模型乙的解答单独入库，模型甲的条目原样保留
    assert "x = 9" in db.get_solution(question_key(QUESTION, "", "模型乙"))["answer"]
    assert db.get_solution(question_key(QUESTION, "", "模型甲"))["answer"] == ANSWER

    # 用模型甲再问一次，重放的才是模型甲自己的解答
    events = asyncio.run(collect(solve_stream(QUESTION, None, "模型甲", None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is True
    assert done["data"]["model"] == "模型甲"


def test_write_back_after_generation(monkeypatch):
    """未命中时实时生成，成功后整套解答回写题库。"""
    from test_agent_loop import FakeClient, content_chunk

    question = "解方程 5x = 10"
    client = FakeClient([[content_chunk("## 答案\n$x = 2$")]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (client, "m"))
    events = asyncio.run(collect(solve_stream(question, None, None, None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False
    stored = db.get_solution(question_key(question, "", MODEL))
    assert stored and "x = 2" in stored["answer"]


def test_followup_turn_not_reused(monkeypatch):
    """会话非首轮不参与复用：即使键命中也要走模型。"""
    db.put_solution(question_key(QUESTION, "", MODEL), QUESTION, ANSWER, "gpt-4o")
    session_id = db.create_session()
    db.add_message(session_id, "user", QUESTION)
    db.add_message(session_id, "assistant", "旧解答")

    from test_agent_loop import FakeClient, content_chunk

    client = FakeClient([[content_chunk(ANSWER)]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (client, "m"))
    events = asyncio.run(collect(solve_stream(QUESTION, None, None, session_id)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False


def test_fewshot_reference_injected(monkeypatch):
    """中等相似：历史解法作为 system 参考注入提示词。"""
    stored_question = "解方程 2x + 3 = 11，求 x 的值"
    db.put_solution(question_key(stored_question, "", MODEL), stored_question, ANSWER, "gpt-4o")

    from test_agent_loop import FakeClient, content_chunk

    client = FakeClient([[content_chunk(ANSWER)]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (client, "m"))
    events = asyncio.run(collect(solve_stream("解方程 2x + 3 = 11", None, None, None)))
    captured = client.last_messages
    assert any("相似题目" in m.get("content", "") for m in captured if m["role"] == "system")
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False


def test_session_delete_cascades_video_and_image():
    """会话删除级联清理：讲题视频记录与成片、用户消息图片一并消失。"""
    session_id = db.create_session()
    mid = db.add_message(session_id, "assistant", "一段固定解答内容")
    # 图片必须挂到消息上才会进入级联清理范围
    image_rel = db.save_image(session_id, b"img-bytes")
    db.add_message(session_id, "user", "题目图片", image_rel)

    video_id = db.create_video(mid)
    video_dir = db.MEDIA_DIR / "video" / str(video_id)
    video_dir.mkdir(parents=True, exist_ok=True)
    (video_dir / "lecture.mp4").write_bytes(b"mp4-bytes")
    db.update_video(video_id, status="success", video_path=f"video/{video_id}/lecture.mp4")

    # 会话详情带 videos 列表
    detail = client.get(f"/api/sessions/{session_id}").json()
    msg = detail["messages"][0]
    assert msg["videos"][0]["id"] == video_id
    assert msg["videos"][0]["video_url"] == f"/api/media/video/{video_id}/lecture.mp4"

    # 删除会话：级联清理视频成片与用户消息图片
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert client.get(f"/api/sessions/{session_id}").status_code == 404
    assert db.get_video(video_id) is None
    assert not (video_dir / "lecture.mp4").exists()
    assert not (db.MEDIA_DIR / image_rel).exists()

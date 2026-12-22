"""题库复用与缓存的测试：OCR 哈希缓存、精确复用、few-shot 注入、
回写、追问跳过、语音与动画内容寻址。"""

import asyncio

from fastapi.testclient import TestClient

from app.agent.solver import solve_stream
from app.ocr import engine as ocr_engine
from app.main import app
from app.store import db
from app.store.similarity import content_hash, question_key, similarity

client = TestClient(app)

ANSWER = "## 思路\n直接移项。\n\n## 步骤\n两边减 1，得 $x = 1$。\n\n## 答案\n$x = 1$"
QUESTION = "解方程 x + 1 = 2"


async def collect(stream):
    return [ev async for ev in stream]


def test_similarity_and_key():
    assert question_key("解方程 x+1=2") == question_key("解方程 x+1=2 ")
    assert question_key("题目A") != question_key("题目B")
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
    db.put_solution(question_key(QUESTION), QUESTION, ANSWER, "gpt-4o")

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


def test_write_back_after_generation(monkeypatch):
    """未命中时实时生成，成功后整套解答回写题库。"""
    from test_agent_loop import FakeClient, content_chunk

    question = "解方程 5x = 10"
    client = FakeClient([[content_chunk("## 答案\n$x = 2$")]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (client, "m"))
    events = asyncio.run(collect(solve_stream(question, None, None, None)))
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False
    stored = db.get_solution(question_key(question))
    assert stored and "x = 2" in stored["answer"]


def test_followup_turn_not_reused(monkeypatch):
    """会话非首轮不参与复用：即使键命中也要走模型。"""
    db.put_solution(question_key(QUESTION), QUESTION, ANSWER, "gpt-4o")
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
    db.put_solution(question_key(stored_question), stored_question, ANSWER, "gpt-4o")

    from test_agent_loop import FakeClient, content_chunk

    client = FakeClient([[content_chunk(ANSWER)]])
    monkeypatch.setattr("app.agent.solver.get_client", lambda alias=None: (client, "m"))
    events = asyncio.run(collect(solve_stream("解方程 2x + 3 = 11", None, None, None)))
    captured = client.last_messages
    assert any("相似题目" in m.get("content", "") for m in captured if m["role"] == "system")
    done = [ev for ev in events if ev["event"] == "done"][0]
    assert done["data"]["reused"] is False


def test_speech_content_addressing(monkeypatch):
    """同内容两条消息共享同一音频地址。"""
    session_a = db.create_session()
    session_b = db.create_session()
    mid_a = db.add_message(session_a, "assistant", ANSWER, model="m")
    mid_b = db.add_message(session_b, "assistant", ANSWER, model="m")

    async def fake_rewrite(content, alias=None):
        return ["朗读"]

    async def fake_synth(segments, out_path):
        import struct
        import wave

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out_path), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(22050)
            f.writeframes(struct.pack("<h", 0))

    from app.api import routes_speech

    monkeypatch.setattr(routes_speech, "rewrite_speech", fake_rewrite)
    monkeypatch.setattr(routes_speech.engine, "synthesize", fake_synth)

    url_a = client.post(f"/api/messages/{mid_a}/speech").json()["url"]
    url_b = client.post(f"/api/messages/{mid_b}/speech").json()["url"]
    assert url_a == url_b
    assert url_a.endswith(f"/{content_hash(ANSWER)}.wav")


def test_anim_instant_success_on_cached_video():
    """成片已存在时任务直接成功，不进渲染。"""
    from app.anim.pipeline import run_task
    from app.anim.renderer import ANIM_DIR
    from app.store.similarity import content_hash

    session_id = db.create_session()
    mid = db.add_message(session_id, "assistant", "一段固定解答内容")
    out = ANIM_DIR / f"{content_hash('一段固定解答内容')}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(b"cached-mp4")

    task_id = db.create_task(mid)
    asyncio.run(run_task(task_id, mid, None))
    task = db.get_task(task_id)
    assert task["status"] == "success"
    assert task["video_path"].endswith(f"{content_hash('一段固定解答内容')}.mp4")
    resp = client.get(f"/api/tasks/{task_id}")
    assert resp.json()["video_url"] == f"/api/media/{task['video_path']}"


def test_latest_task_endpoint_and_session_restore():
    """刷新恢复接口：最新任务查询与会话详情附带恢复状态。"""
    session_id = db.create_session()
    mid = db.add_message(session_id, "assistant", "解答内容 X")
    # 没有任务时 404
    assert client.get(f"/api/messages/{mid}/tasks/latest").status_code == 404
    task_id = db.create_task(mid)
    db.update_task(task_id, status="rendering", attempt=1)
    latest = client.get(f"/api/messages/{mid}/tasks/latest").json()
    assert latest["id"] == task_id and latest["status"] == "rendering"
    # 会话详情带 latest_task；成片存在时还带语音地址
    detail = client.get(f"/api/sessions/{session_id}").json()
    msg = detail["messages"][0]
    assert msg["latest_task"]["id"] == task_id
    assert "speech_url" not in msg  # 语音文件不存在时不给地址

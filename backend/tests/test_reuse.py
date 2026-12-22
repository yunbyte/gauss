"""题库复用与缓存的测试：OCR 哈希缓存、精确复用、few-shot 注入、
回写、追问跳过、语音与动画内容寻址。"""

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


def test_speech_versions_are_independent(monkeypatch):
    """语音按消息多版本存储：不同消息各自成版，同消息多版并存。"""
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

    url_a = client.post(f"/api/messages/{mid_a}/speech").json()["versions"][0]["url"]
    url_b = client.post(f"/api/messages/{mid_b}/speech").json()["versions"][0]["url"]
    assert url_a != url_b


def test_anim_task_delete_and_session_delete_cascade(monkeypatch):
    """任务删除清文件；会话删除级联清理消息、任务、语音与图片。"""
    from app.anim.pipeline import run_task
    from app.anim.renderer import ANIM_DIR

    session_id = db.create_session()
    mid = db.add_message(session_id, "assistant", "一段固定解答内容")
    # 图片必须挂到消息上才会进入级联清理范围
    image_rel = db.save_image(session_id, b"img-bytes")
    db.add_message(session_id, "user", "题目图片", image_rel)
    speech_rel = "speech/test-del.wav"
    speech_dir = db.MEDIA_DIR / "speech"
    speech_dir.mkdir(parents=True, exist_ok=True)
    (speech_dir / "test-del.wav").write_bytes(b"audio")
    db.add_speech(mid, speech_rel)

    # 生成与渲染都打桩：避免真实 LLM 调用与真实渲染
    async def fake_generate(content, alias=None):
        return "class GaussAnim(Scene):\n    pass"

    async def fake_render(code, out_path):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"mp4-bytes")

    monkeypatch.setattr("app.anim.pipeline.generate_anim_script", fake_generate)
    monkeypatch.setattr("app.anim.pipeline.render", fake_render)
    task_id = db.create_task(mid)
    asyncio.run(run_task(task_id, mid, None))
    task = db.get_task(task_id)
    assert task["status"] == "success"
    assert task["video_path"].endswith(f"task_{task_id}.mp4")

    # 会话详情带 tasks 与 speeches 列表
    detail = client.get(f"/api/sessions/{session_id}").json()
    msg = detail["messages"][0]
    assert msg["tasks"][0]["id"] == task_id
    assert msg["tasks"][0]["video_url"] == f"/api/media/{task['video_path']}"
    assert msg["speeches"][0]["path"] == speech_rel

    # 删除单个任务：文件与记录一并消失
    assert client.delete(f"/api/tasks/{task_id}").status_code == 200
    assert db.get_task(task_id) is None
    assert not (db.MEDIA_DIR / task["video_path"]).exists()

    # 删除会话：级联清理语音文件与用户消息图片
    assert client.delete(f"/api/sessions/{session_id}").status_code == 200
    assert client.get(f"/api/sessions/{session_id}").status_code == 404
    assert not (speech_dir / "test-del.wav").exists()
    assert not (db.MEDIA_DIR / image_rel).exists()

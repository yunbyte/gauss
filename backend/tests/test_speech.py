"""语音模块测试：多版本生成、查询与删除。

合成与改写的网络调用在测试里打桩，只验证路由逻辑与解析规则。
"""

import json

from fastapi.testclient import TestClient

from app.main import app
from app.store import db
from app.tts.rewriter import parse_segments

client = TestClient(app)


def test_parse_segments_json_array():
    raw = '["先看题目条件。", "第二步移项得 x = 4。"]'
    assert parse_segments(raw) == ["先看题目条件。", "第二步移项得 x = 4。"]


def test_parse_segments_json_in_code_fence():
    raw = '```json\n["第一段", "第二段"]\n```'
    assert parse_segments(raw) == ["第一段", "第二段"]


def test_parse_segments_fallback_plain_text():
    raw = "第一段。\n\n2. 第二段，带序号。\n\n## 答案是 4"
    segments = parse_segments(raw)
    assert segments == ["第一段。", "第二段，带序号。", "答案是 4"]


def test_parse_segments_drops_empty_items():
    assert parse_segments('["", "有内容"]') == ["有内容"]


def test_speech_route_404_branches():
    # 消息不存在
    assert client.post("/api/messages/999999/speech").status_code == 404
    assert client.get("/api/messages/999999/speech").status_code == 404
    # 用户消息没有朗读
    session_id = db.create_session()
    user_msg = db.add_message(session_id, "user", "题目")
    assert client.post(f"/api/messages/{user_msg}/speech").status_code == 404


def _stub_speech(monkeypatch):
    async def fake_rewrite(content, alias=None):
        return ["朗读内容"]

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


def test_speech_generate_is_idempotent(monkeypatch):
    """每条解答一版语音：重复请求返回同一版本，不重复合成。"""
    _stub_speech(monkeypatch)
    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "## 答案\n$x=4$", model="gpt-4o")

    first = client.post(f"/api/messages/{message_id}/speech").json()["versions"]
    assert len(first) == 1
    second = client.post(f"/api/messages/{message_id}/speech").json()["versions"]
    assert len(second) == 1
    assert second[0]["id"] == first[0]["id"]
    assert second[0]["url"] == first[0]["url"]
    # 媒体访问可用
    assert client.get(first[0]["url"]).status_code == 200


def test_speech_versions_in_session_detail(monkeypatch):
    _stub_speech(monkeypatch)
    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "答案内容")
    client.post(f"/api/messages/{message_id}/speech")
    detail = client.get(f"/api/sessions/{session_id}").json()
    speeches = detail["messages"][0]["speeches"]
    assert len(speeches) == 1 and speeches[0]["url"].startswith("/api/media/speech/")

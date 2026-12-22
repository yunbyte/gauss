"""语音模块测试：口播稿解析与 speech 路由的分支。

合成与改写的网络调用在测试里打桩，只验证路由逻辑与解析规则。
"""

import json

from fastapi.testclient import TestClient

from app.main import app
from app.store import db
from app.tts.rewriter import parse_segments

client = TestClient(app)


def test_normalize_reading_converts_fractions():
    """斜杠与 LaTeX 分数统一转成「分母 分之 分子」的朗读顺序。"""
    from app.tts.rewriter import normalize_reading

    assert normalize_reading("x 等于 15/3") == "x 等于 3 分之 15"
    assert normalize_reading(r"\frac{15}{3}") == "3 分之 15"
    assert normalize_reading("速度是 13千米/小时，x = 1/2") == "速度是 13千米/小时，x = 2 分之 1"


def test_parse_segments_applies_reading_normalization():
    segments = parse_segments('["解得 x = 15/3。"]')
    assert segments == ["解得 x = 3 分之 15。"]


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


def test_speech_generate_with_stubs(monkeypatch):
    """打桩改写与合成，验证生成后幂等返回与 GET 查询。"""
    from app.store.similarity import content_hash

    content = "## 答案\n$x=4$"
    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", content, model="gpt-4o")

    async def fake_rewrite(item, alias=None):
        return ["x 等于四。"]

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

    resp = client.post(f"/api/messages/{message_id}/speech")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert url.endswith(f"/{content_hash(content)}.wav")
    # 幂等：再次生成仍返回同一地址
    assert client.post(f"/api/messages/{message_id}/speech").json()["url"] == url
    # GET 查询与媒体访问
    assert client.get(f"/api/messages/{message_id}/speech").json()["url"] == url
    media = client.get(url)
    assert media.status_code == 200


def test_speech_query_before_generate_404():
    session_id = db.create_session()
    message_id = db.add_message(session_id, "assistant", "答案")
    assert client.get(f"/api/messages/{message_id}/speech").status_code == 404

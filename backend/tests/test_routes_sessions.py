"""会话路由测试：CRUD、SSE 错误路径、媒体访问边界与纯图片会话的命名。"""

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.agent.solver import solve_stream
from app.main import app
from app.store import db

client = TestClient(app)


async def _collect(stream):
    return [ev async for ev in stream]


def test_session_crud_roundtrip():
    created = client.post("/api/sessions").json()
    assert created["id"]
    detail = client.get(f"/api/sessions/{created['id']}").json()
    assert detail["id"] == created["id"]
    assert detail["messages"] == []
    assert any(item["id"] == created["id"] for item in client.get("/api/sessions").json()["sessions"])


def test_get_unknown_session_404():
    assert client.get("/api/sessions/no-such").status_code == 404


def test_solve_validations():
    created = client.post("/api/sessions").json()
    # 空题目
    resp = client.post(f"/api/sessions/{created['id']}/solve", data={"text": ""})
    assert resp.status_code == 400
    # 会话不存在
    resp = client.post("/api/sessions/no-such/solve", data={"text": "题目"})
    assert resp.status_code == 404


def test_solve_unknown_alias_emits_error_event(monkeypatch):
    """模型别名不存在时，SSE 返回可读的 error 事件而不是 5xx。

    关闭题库复用，避免之前测试写入的解答抢先命中。
    """
    monkeypatch.setenv("GAUSS_REUSE", "0")
    created = client.post("/api/sessions").json()
    resp = client.post(
        f"/api/sessions/{created['id']}/solve",
        data={"text": "解方程 x+1=2", "model": "no-such-alias"},
    )
    assert resp.status_code == 200
    assert "event: error" in resp.text
    assert "no-such-alias" in resp.text


def test_media_access_and_traversal():
    session_id = db.create_session()
    relative = db.save_image(session_id, b"fake-bytes")
    resp = client.get(f"/api/media/{relative}")
    assert resp.status_code == 200
    assert resp.content == b"fake-bytes"
    # 越界路径与不存在文件一律 404
    assert client.get("/api/media/../secrets.json").status_code in (404, 400)
    assert client.get("/api/media/no/such.png").status_code == 404


def test_image_only_session_title_uses_local_time(monkeypatch):
    """纯图片会话按本地时间命名：时区设成东八区后，标题里应是东八区的时间。"""
    from test_agent_loop import FakeClient, content_chunk

    async def fake_recognize(image_bytes):
        return "识别文本"

    def fake_get_client(alias=None):
        return FakeClient([[content_chunk("## 答案\n$x = 1$")]]), "m"

    monkeypatch.setattr("app.agent.solver.recognize", fake_recognize)
    monkeypatch.setattr("app.agent.solver.get_client", fake_get_client)

    original_tz = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Shanghai"
    time.tzset()
    try:
        shanghai = timezone(timedelta(hours=8))
        before = datetime.now(shanghai).strftime("%m-%d %H:%M")
        session_id = db.create_session()
        events = asyncio.run(_collect(solve_stream("", b"image-bytes", None, session_id)))
        after = datetime.now(shanghai).strftime("%m-%d %H:%M")
    finally:
        if original_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original_tz
        time.tzset()

    assert [ev["event"] for ev in events][-1] == "done"
    title = next(item["title"] for item in db.list_sessions() if item["id"] == session_id)
    assert title in {"图片题 " + before, "图片题 " + after}

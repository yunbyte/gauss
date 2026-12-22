"""会话路由测试：CRUD、SSE 错误路径与媒体访问边界。"""

from fastapi.testclient import TestClient

from app.main import app
from app.store import db

client = TestClient(app)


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

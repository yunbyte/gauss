"""store 模块的持久化测试。conftest 已把数据目录指到临时目录。"""

import pytest

from app.store import db


@pytest.fixture()
def session_id():
    return db.create_session("测试会话")


def test_create_and_list(session_id):
    items = db.list_sessions()
    assert any(item["id"] == session_id and item["title"] == "测试会话" for item in items)


def test_message_roundtrip(session_id):
    db.add_message(session_id, "user", "解方程 x+1=2")
    db.add_message(session_id, "assistant", "## 答案\n$x=1$", model="gpt-4o")
    rows = db.get_messages(session_id)
    assert [row.role for row in rows] == ["user", "assistant"]
    assert rows[1].model == "gpt-4o"


def test_rename_and_touch(session_id):
    db.rename_session(session_id, "新标题")
    titles = {item["id"]: item["title"] for item in db.list_sessions()}
    assert titles[session_id] == "新标题"


def test_image_save_and_resolve(session_id):
    relative = db.save_image(session_id, b"fake-image-bytes")
    assert relative.startswith(f"{session_id}/")
    target = db.resolve_media(relative)
    assert target is not None and target.read_bytes() == b"fake-image-bytes"


def test_resolve_media_rejects_traversal():
    assert db.resolve_media("../secrets.json") is None
    assert db.resolve_media("no/such/file.jpg") is None

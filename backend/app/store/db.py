"""会话与消息的 SQLite 持久化，以及用户消息图片的文件存储。

标准库 sqlite3，WAL 模式，模块级单连接由锁串行化访问；调用都在
事件循环线程内直接执行，单次操作毫秒级，不构成阻塞热点。
库文件与媒体目录默认在仓库 data/ 下，可用环境变量 GAUSS_DATA 改指它处。
"""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
DATA_DIR = Path(os.environ.get("GAUSS_DATA") or ROOT_DIR / "data")
DB_PATH = DATA_DIR / "db" / "gauss.db"
MEDIA_DIR = DATA_DIR / "media"

_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None


def _connect() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CONN = sqlite3.connect(DB_PATH, check_same_thread=False)
        _CONN.row_factory = sqlite3.Row
        _CONN.execute("PRAGMA journal_mode=WAL")
        _CONN.execute("PRAGMA foreign_keys=ON")
        _CONN.executescript(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                image_path TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
            """
        )
        _CONN.commit()
    return _CONN


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class MessageRow:
    """一条消息的存储形态；image_path 是相对媒体根目录的路径。"""

    id: int
    session_id: str
    role: str
    content: str
    image_path: str
    model: str
    created_at: str


def create_session(title: str = "") -> str:
    """新建会话，返回会话 ID。"""
    session_id = uuid.uuid4().hex[:12]
    now = _now()
    with _LOCK:
        _connect().execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (session_id, title, now, now),
        )
        _CONN.commit()
    return session_id


def rename_session(session_id: str, title: str) -> None:
    with _LOCK:
        _connect().execute(
            "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
            (title, _now(), session_id),
        )
        _CONN.commit()


def touch_session(session_id: str) -> None:
    with _LOCK:
        _connect().execute(
            "UPDATE sessions SET updated_at = ? WHERE id = ?", (_now(), session_id)
        )
        _CONN.commit()


def list_sessions() -> list[dict]:
    """会话列表，按最近更新倒序。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def session_exists(session_id: str) -> bool:
    with _LOCK:
        row = _connect().execute(
            "SELECT 1 FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
    return row is not None


def get_messages(session_id: str) -> list[MessageRow]:
    with _LOCK:
        rows = _connect().execute(
            "SELECT id, session_id, role, content, image_path, model, created_at"
            " FROM messages WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    return [MessageRow(**dict(row)) for row in rows]


def add_message(session_id: str, role: str, content: str, image_path: str = "", model: str = "") -> int:
    """追加一条消息并刷新会话时间戳，返回消息 ID。"""
    with _LOCK:
        conn = _connect()
        cursor = conn.execute(
            "INSERT INTO messages (session_id, role, content, image_path, model, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (session_id, role, content, image_path, model, _now()),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (_now(), session_id))
        conn.commit()
    return cursor.lastrowid


def get_message(message_id: int) -> MessageRow | None:
    """按 ID 取单条消息，供语音生成等按消息维度的操作。"""
    with _LOCK:
        row = _connect().execute(
            "SELECT id, session_id, role, content, image_path, model, created_at"
            " FROM messages WHERE id = ?",
            (message_id,),
        ).fetchone()
    return MessageRow(**dict(row)) if row else None


def save_image(session_id: str, image_bytes: bytes, suffix: str = ".jpg") -> str:
    """用户消息图片落盘，返回相对媒体根目录的路径。"""
    relative = f"{session_id}/{uuid.uuid4().hex[:12]}{suffix}"
    target = MEDIA_DIR / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(image_bytes)
    return relative


def resolve_media(relative: str) -> Path | None:
    """媒体相对路径转绝对路径，越界路径一律拒绝。"""
    root = MEDIA_DIR.resolve()
    target = (root / relative).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target

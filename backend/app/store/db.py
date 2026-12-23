"""会话与消息的 SQLite 持久化，以及用户消息图片的文件存储。

标准库 sqlite3，WAL 模式，模块级单连接由锁串行化访问；调用都在
事件循环线程内直接执行，单次操作毫秒级，不构成阻塞热点。
库文件与媒体目录默认在仓库 data/ 下，可用环境变量 GAUSS_DATA 改指它处。
"""

from __future__ import annotations

import hashlib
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
                title TEXT NOT NULL,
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
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempt INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                video_path TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ocr_cache (
                hash TEXT PRIMARY KEY,
                markdown TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS solutions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT NOT NULL UNIQUE,
                question TEXT NOT NULL,
                answer TEXT NOT NULL,
                model TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS speeches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                path TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kb_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                markdown TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kb_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                text TEXT NOT NULL,
                normalized TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, seq);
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


def create_task(message_id: int) -> int:
    """登记一个动画渲染任务，返回任务 ID。"""
    now = _now()
    with _LOCK:
        conn = _connect()
        cursor = conn.execute(
            "INSERT INTO tasks (message_id, status, created_at, updated_at) VALUES (?, 'pending', ?, ?)",
            (message_id, now, now),
        )
        conn.commit()
    return cursor.lastrowid


def update_task(
    task_id: int,
    status: str | None = None,
    attempt: int | None = None,
    error: str | None = None,
    video_path: str | None = None,
) -> None:
    """按字段更新任务，未给的字段保持原值。"""
    sets, params = [], []
    for column, value in (
        ("status", status),
        ("attempt", attempt),
        ("error", error),
        ("video_path", video_path),
    ):
        if value is not None:
            sets.append(f"{column} = ?")
            params.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    params.append(_now())
    params.append(task_id)
    with _LOCK:
        _connect().execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)
        _CONN.commit()


def get_task(task_id: int) -> dict | None:
    with _LOCK:
        row = _connect().execute(
            "SELECT id, message_id, status, attempt, error, video_path, created_at, updated_at"
            " FROM tasks WHERE id = ?",
            (task_id,),
        ).fetchone()
    return dict(row) if row else None


def mark_interrupted_tasks() -> None:
    """服务启动时把上次遗留的未完成任务标记失败，避免永远轮询。"""
    with _LOCK:
        _connect().execute(
            "UPDATE tasks SET status = 'failed', error = '服务重启，任务中断', updated_at = ?"
            " WHERE status IN ('pending', 'rendering')",
            (_now(),),
        )
        _CONN.commit()


def get_ocr_cache(image_bytes: bytes) -> str | None:
    """按图片字节哈希取识别缓存，未命中返回 None。"""
    digest = hashlib.sha256(image_bytes).hexdigest()
    with _LOCK:
        row = _connect().execute(
            "SELECT markdown FROM ocr_cache WHERE hash = ?", (digest,)
        ).fetchone()
    return row["markdown"] if row else None


def put_ocr_cache(image_bytes: bytes, markdown: str) -> None:
    digest = hashlib.sha256(image_bytes).hexdigest()
    with _LOCK:
        _connect().execute(
            "INSERT OR REPLACE INTO ocr_cache (hash, markdown, created_at) VALUES (?, ?, ?)",
            (digest, markdown, _now()),
        )
        _CONN.commit()


def get_solution(key: str) -> dict | None:
    """按精确键取题库解答，未命中返回 None。"""
    with _LOCK:
        row = _connect().execute(
            "SELECT key, question, answer, model, created_at FROM solutions WHERE key = ?",
            (key,),
        ).fetchone()
    return dict(row) if row else None


def put_solution(key: str, question: str, answer: str, model: str = "") -> None:
    """写回题库；同键覆盖（模型升级后新答案替换旧答案）。"""
    with _LOCK:
        _connect().execute(
            "INSERT OR REPLACE INTO solutions (key, question, answer, model, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (key, question, answer, model, _now()),
        )
        _CONN.commit()


def all_solutions() -> list[dict]:
    """全部题库条目，供词面相似检索线性扫描。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT key, question, answer, model FROM solutions ORDER BY id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def find_similar_solution(text: str, min_sim: float, max_sim: float) -> dict | None:
    """找与 text 相似度落在 [min_sim, max_sim) 的最相似题库条目。"""
    from app.store.similarity import similarity

    best: dict | None = None
    best_sim = 0.0
    for row in all_solutions():
        sim = similarity(text, row["question"])
        if min_sim <= sim < max_sim and sim > best_sim:
            best, best_sim = row, sim
    return best


def get_latest_task(message_id: int) -> dict | None:
    """某条消息最近一次动画任务，供刷新后恢复进度。"""
    tasks = get_tasks_for_message(message_id)
    return tasks[0] if tasks else None


def get_tasks_for_message(message_id: int) -> list[dict]:
    """某条消息的全部动画任务，最新在前。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT id, message_id, status, attempt, error, video_path, created_at, updated_at"
            " FROM tasks WHERE message_id = ? ORDER BY id DESC",
            (message_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def delete_task(task_id: int) -> str | None:
    """删除任务记录，返回其成片的相对路径供调用方清文件。"""
    with _LOCK:
        row = _connect().execute(
            "SELECT video_path FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        _connect().execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        _CONN.commit()
    return row["video_path"] or None


def add_speech(message_id: int, path: str) -> int:
    """登记一版讲解音频，返回版本 ID。"""
    with _LOCK:
        conn = _connect()
        cursor = conn.execute(
            "INSERT INTO speeches (message_id, path, created_at) VALUES (?, ?, ?)",
            (message_id, path, _now()),
        )
        conn.commit()
    return cursor.lastrowid


def list_speeches(message_id: int) -> list[dict]:
    """某条消息的语音版本（当前每条至多一版），最新在前。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT id, message_id, path, created_at FROM speeches"
            " WHERE message_id = ? ORDER BY id DESC",
            (message_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_speech(speech_id: int) -> dict | None:
    with _LOCK:
        row = _connect().execute(
            "SELECT id, message_id, path, created_at FROM speeches WHERE id = ?",
            (speech_id,),
        ).fetchone()
    return dict(row) if row else None


def delete_session(session_id: str) -> list[str]:
    """删除会话及全部关联记录，返回需要清理的媒体相对路径列表。"""
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT id FROM messages WHERE session_id = ?", (session_id,)
        ).fetchall()
        message_ids = [row["id"] for row in rows]
        files: list[str] = []
        for row in conn.execute(
            "SELECT image_path FROM messages WHERE session_id = ? AND image_path != ''",
            (session_id,),
        ).fetchall():
            files.append(row["image_path"])
        if message_ids:
            marks = ",".join("?" for _ in message_ids)
            for row in conn.execute(
                f"SELECT video_path FROM tasks WHERE message_id IN ({marks}) AND video_path != ''",
                message_ids,
            ).fetchall():
                files.append(row["video_path"])
            for row in conn.execute(
                f"SELECT path FROM speeches WHERE message_id IN ({marks})",
                message_ids,
            ).fetchall():
                files.append(row["path"])
            conn.execute(f"DELETE FROM tasks WHERE message_id IN ({marks})", message_ids)
            conn.execute(f"DELETE FROM speeches WHERE message_id IN ({marks})", message_ids)
        conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        conn.commit()
    return files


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


# ---------- 知识库：文档与检索块 ----------


def add_kb_document(doc_id: str, filename: str, file_type: str, size: int) -> None:
    """登记一个知识文档，初始状态 pending，等待后台解析。"""
    now = _now()
    with _LOCK:
        _connect().execute(
            "INSERT INTO kb_documents (id, filename, file_type, size, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'pending', ?, ?)",
            (doc_id, filename, file_type, size, now, now),
        )
        _connect().commit()


def update_kb_document(doc_id: str, *, status: str | None = None, error: str | None = None,
                       markdown: str | None = None) -> None:
    """按字段更新文档状态；没传的字段保持原样。"""
    fields, values = [], []
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if error is not None:
        fields.append("error = ?")
        values.append(error)
    if markdown is not None:
        fields.append("markdown = ?")
        values.append(markdown)
    fields.append("updated_at = ?")
    values.append(_now())
    values.append(doc_id)
    with _LOCK:
        _connect().execute(f"UPDATE kb_documents SET {', '.join(fields)} WHERE id = ?", values)
        _connect().commit()


def get_kb_document(doc_id: str) -> dict | None:
    """单个文档，附块数统计。"""
    with _LOCK:
        row = _connect().execute(
            "SELECT d.*, (SELECT COUNT(*) FROM kb_chunks c WHERE c.doc_id = d.id) AS chunk_count"
            " FROM kb_documents d WHERE d.id = ?",
            (doc_id,),
        ).fetchone()
    return dict(row) if row else None


def list_kb_documents() -> list[dict]:
    """全部文档，按入库时间倒序。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT d.*, (SELECT COUNT(*) FROM kb_chunks c WHERE c.doc_id = d.id) AS chunk_count"
            " FROM kb_documents d ORDER BY d.created_at DESC, d.id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def delete_kb_document(doc_id: str) -> bool:
    """删除文档；块随外键级联删除。返回是否真的删了。"""
    with _LOCK:
        conn = _connect()
        cur = conn.execute("DELETE FROM kb_documents WHERE id = ?", (doc_id,))
        conn.commit()
    return cur.rowcount > 0


def replace_kb_chunks(doc_id: str, chunks: list[str]) -> None:
    """整体重写一个文档的检索块；normalized 存归一文本供词面检索。"""
    from app.store.similarity import normalize_question

    now = _now()
    with _LOCK:
        conn = _connect()
        conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
        conn.executemany(
            "INSERT INTO kb_chunks (doc_id, seq, text, normalized, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                (doc_id, seq, text, normalize_question(text), now)
                for seq, text in enumerate(chunks, 1)
            ],
        )
        conn.commit()


def get_kb_chunks(doc_id: str) -> list[dict]:
    """按序返回文档的全部分块。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT seq, text FROM kb_chunks WHERE doc_id = ? ORDER BY seq", (doc_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def find_kb_chunks(query: str, top_k: int, min_score: float) -> list[dict]:
    """按查询词面包含度线性扫描全部块，返回得分达标的 top_k 条。

    块远长于题目，余弦会被块长稀释，这里用 containment（查询侧
    包含度）打分，阈值见调用方。
    """
    from app.store.similarity import containment

    scored: list[tuple[float, dict]] = []
    with _LOCK:
        rows = _connect().execute(
            "SELECT c.seq, c.text, d.filename FROM kb_chunks c"
            " JOIN kb_documents d ON d.id = c.doc_id WHERE d.status = 'ready'"
        ).fetchall()
    for row in rows:
        score = containment(query, row["text"])
        if score >= min_score:
            scored.append((score, dict(row)))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [dict(item[1], score=round(item[0], 3)) for item in scored[:top_k]]


def mark_interrupted_kb_documents() -> None:
    """服务重启时把遗留的解析中文档统一标记失败，避免状态悬空。"""
    with _LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE kb_documents SET status = 'failed', error = '服务重启中断解析'"
            " WHERE status IN ('pending', 'parsing')"
        )
        conn.commit()

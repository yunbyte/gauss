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
            CREATE TABLE IF NOT EXISTS videos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                stage TEXT NOT NULL DEFAULT '',
                attempt INTEGER NOT NULL DEFAULT 0,
                error TEXT NOT NULL DEFAULT '',
                video_path TEXT NOT NULL DEFAULT '',
                storyboard TEXT NOT NULL DEFAULT '',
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
            CREATE TABLE IF NOT EXISTS kb_documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                file_type TEXT NOT NULL,
                size INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                error TEXT NOT NULL DEFAULT '',
                markdown TEXT NOT NULL DEFAULT '',
                doc_kind TEXT NOT NULL DEFAULT '',
                answer_doc_id TEXT REFERENCES kb_documents(id),
                pages INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS kb_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_id TEXT NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL,
                text TEXT NOT NULL,
                normalized TEXT NOT NULL,
                kind TEXT NOT NULL DEFAULT '',
                q_from INTEGER,
                q_to INTEGER,
                title TEXT NOT NULL DEFAULT '',
                page_from INTEGER,
                page_to INTEGER,
                embedding BLOB,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, seq);
            """
        )
        _migrate_kb(_CONN)
        _CONN.commit()
    return _CONN


# 知识库表在基础结构之上追加的列；旧库启动时按此逐列补齐
_KB_DOC_COLUMNS = {
    "doc_kind": "TEXT NOT NULL DEFAULT ''",
    "answer_doc_id": "TEXT REFERENCES kb_documents(id)",
    "pages": "INTEGER NOT NULL DEFAULT 0",
}
_KB_CHUNK_COLUMNS = {
    "kind": "TEXT NOT NULL DEFAULT ''",
    "q_from": "INTEGER",
    "q_to": "INTEGER",
    "title": "TEXT NOT NULL DEFAULT ''",
    "page_from": "INTEGER",
    "page_to": "INTEGER",
    "embedding": "BLOB",
}


def _migrate_kb(conn: sqlite3.Connection) -> None:
    """知识库表按需补列，可重复执行。

    首次补列说明库还是旧的块结构（无类型与题号），旧块已不满足新的
    检索语义，统一清掉并把未失败的文档标记为需重新上传。
    """
    doc_cols = {row[1] for row in conn.execute("PRAGMA table_info(kb_documents)")}
    chunk_cols = {row[1] for row in conn.execute("PRAGMA table_info(kb_chunks)")}
    added = False
    for name, decl in _KB_DOC_COLUMNS.items():
        if name not in doc_cols:
            conn.execute(f"ALTER TABLE kb_documents ADD COLUMN {name} {decl}")
            added = True
    for name, decl in _KB_CHUNK_COLUMNS.items():
        if name not in chunk_cols:
            conn.execute(f"ALTER TABLE kb_chunks ADD COLUMN {name} {decl}")
            added = True
    if added:
        conn.execute("DELETE FROM kb_chunks")
        conn.execute(
            "UPDATE kb_documents SET status = 'failed',"
            " error = '知识库结构已升级，请删除后重新上传'"
            " WHERE status != 'failed'"
        )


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


# ---------- 讲题视频 ----------


def create_video(message_id: int) -> int:
    """登记一个讲题视频任务，返回任务 ID。"""
    now = _now()
    with _LOCK:
        conn = _connect()
        cursor = conn.execute(
            "INSERT INTO videos (message_id, status, created_at, updated_at) VALUES (?, 'pending', ?, ?)",
            (message_id, now, now),
        )
        conn.commit()
    return cursor.lastrowid


def update_video(
    video_id: int,
    status: str | None = None,
    stage: str | None = None,
    attempt: int | None = None,
    error: str | None = None,
    video_path: str | None = None,
    storyboard: str | None = None,
) -> None:
    """按字段更新任务（含当前阶段，供前端透出卡点），未给的保持原值。"""
    sets, params = [], []
    for column, value in (
        ("status", status),
        ("stage", stage),
        ("attempt", attempt),
        ("error", error),
        ("video_path", video_path),
        ("storyboard", storyboard),
    ):
        if value is not None:
            sets.append(f"{column} = ?")
            params.append(value)
    if not sets:
        return
    sets.append("updated_at = ?")
    params.append(_now())
    params.append(video_id)
    with _LOCK:
        _connect().execute(f"UPDATE videos SET {', '.join(sets)} WHERE id = ?", params)
        _CONN.commit()


_VIDEO_COLUMNS = (
    "id, message_id, status, stage, attempt, error, video_path, storyboard, created_at, updated_at"
)


def get_video(video_id: int) -> dict | None:
    with _LOCK:
        row = _connect().execute(
            f"SELECT {_VIDEO_COLUMNS} FROM videos WHERE id = ?", (video_id,)
        ).fetchone()
    return dict(row) if row else None


def get_videos_for_message(message_id: int) -> list[dict]:
    """某条消息的视频任务，最新在前（当前每条至多一版）。"""
    with _LOCK:
        rows = _connect().execute(
            f"SELECT {_VIDEO_COLUMNS} FROM videos WHERE message_id = ? ORDER BY id DESC",
            (message_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_latest_video(message_id: int) -> dict | None:
    videos = get_videos_for_message(message_id)
    return videos[0] if videos else None


def delete_video(video_id: int) -> str | None:
    """删除视频任务记录，返回其成片相对路径供调用方清理文件。"""
    with _LOCK:
        row = _connect().execute(
            "SELECT video_path FROM videos WHERE id = ?", (video_id,)
        ).fetchone()
        if row is None:
            return None
        _connect().execute("DELETE FROM videos WHERE id = ?", (video_id,))
        _CONN.commit()
    return row["video_path"] or None


def mark_interrupted_videos() -> None:
    """服务启动时把上次遗留的未完成视频任务标记失败，避免永远轮询。"""
    with _LOCK:
        _connect().execute(
            "UPDATE videos SET status = 'failed', error = '服务重启，任务中断', updated_at = ?"
            " WHERE status IN ('pending', 'running')",
            (_now(),),
        )
        _CONN.commit()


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
                f"SELECT video_path FROM videos WHERE message_id IN ({marks}) AND video_path != ''",
                message_ids,
            ).fetchall():
                files.append(row["video_path"])
            conn.execute(f"DELETE FROM videos WHERE message_id IN ({marks})", message_ids)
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


def add_kb_document(doc_id: str, filename: str, file_type: str, size: int,
                    doc_kind: str = "") -> None:
    """登记一个知识文档，初始状态 pending，等待后台解析。"""
    now = _now()
    with _LOCK:
        _connect().execute(
            "INSERT INTO kb_documents (id, filename, file_type, size, status, doc_kind,"
            " created_at, updated_at)"
            " VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)",
            (doc_id, filename, file_type, size, doc_kind, now, now),
        )
        _connect().commit()


def update_kb_document(doc_id: str, *, status: str | None = None, error: str | None = None,
                       markdown: str | None = None, doc_kind: str | None = None,
                       pages: int | None = None) -> None:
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
    if doc_kind is not None:
        fields.append("doc_kind = ?")
        values.append(doc_kind)
    if pages is not None:
        fields.append("pages = ?")
        values.append(pages)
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
    """全部文档，按入库时间倒序，附块数与配对答案的文件名。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT d.*,"
            " (SELECT COUNT(*) FROM kb_chunks c WHERE c.doc_id = d.id) AS chunk_count,"
            " a.filename AS answer_filename"
            " FROM kb_documents d LEFT JOIN kb_documents a ON a.id = d.answer_doc_id"
            " ORDER BY d.created_at DESC, d.id DESC"
        ).fetchall()
    return [dict(row) for row in rows]


def delete_kb_document(doc_id: str) -> bool:
    """删除文档；块随外键级联删除。返回是否真的删了。"""
    with _LOCK:
        conn = _connect()
        # 引用它的试卷的配对字段同步清空，避免悬空引用
        conn.execute(
            "UPDATE kb_documents SET answer_doc_id = NULL, updated_at = ?"
            " WHERE answer_doc_id = ?",
            (_now(), doc_id),
        )
        cur = conn.execute("DELETE FROM kb_documents WHERE id = ?", (doc_id,))
        conn.commit()
    return cur.rowcount > 0


def set_kb_answer(doc_id: str, answer_doc_id: str | None) -> bool:
    """设置或清除试卷配对的答案文档；answer_doc_id 传 None 为清除。"""
    with _LOCK:
        cur = _connect().execute(
            "UPDATE kb_documents SET answer_doc_id = ?, updated_at = ? WHERE id = ?",
            (answer_doc_id, _now(), doc_id),
        )
        _connect().commit()
    return cur.rowcount > 0


def replace_kb_chunks(doc_id: str, chunks: list[dict]) -> None:
    """整体重写一个文档的检索块；normalized 存归一文本供词面检索。

    块是核对流程的草稿或确认后的正式块，两种状态都用本函数落库；
    每次重写都产生新 id，向量矩阵的版本号随之变化，检索缓存自动失效。
    """
    from app.store.similarity import normalize_question

    now = _now()
    with _LOCK:
        conn = _connect()
        conn.execute("DELETE FROM kb_chunks WHERE doc_id = ?", (doc_id,))
        conn.executemany(
            "INSERT INTO kb_chunks (doc_id, seq, text, normalized, kind, q_from, q_to,"
            " title, page_from, page_to, embedding, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    doc_id,
                    seq,
                    chunk["text"],
                    normalize_question(chunk["text"]),
                    chunk.get("kind", ""),
                    chunk.get("q_from"),
                    chunk.get("q_to"),
                    chunk.get("title", ""),
                    chunk.get("page_from"),
                    chunk.get("page_to"),
                    chunk.get("embedding"),
                    now,
                )
                for seq, chunk in enumerate(chunks, 1)
            ],
        )
        conn.commit()


def set_chunk_embeddings(doc_id: str, vectors: dict[int, "object"]) -> None:
    """确认入库时把算出的向量按块序号写回块表（np.ndarray → BLOB）。"""
    import numpy as np

    with _LOCK:
        conn = _connect()
        conn.executemany(
            "UPDATE kb_chunks SET embedding = ? WHERE doc_id = ? AND seq = ?",
            [
                (np.asarray(vector, dtype=np.float32).tobytes(), doc_id, seq)
                for seq, vector in vectors.items()
            ],
        )
        conn.commit()


def get_kb_chunks(doc_id: str) -> list[dict]:
    """按序返回文档的全部分块，含类型、题号与页码。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT seq, kind, q_from, q_to, title, page_from, page_to, text,"
            " (embedding IS NOT NULL) AS embedded"
            " FROM kb_chunks WHERE doc_id = ? ORDER BY seq",
            (doc_id,),
        ).fetchall()
    return [dict(row) for row in rows]


# 已入库块向量矩阵的内存缓存：(行数, 最大块 id) 变了才重建。
# 块表任何一次重写都产生新 id，删除会减少行数，两种变化都逃不过版本号
_VEC_CACHE: tuple | None = None


def _embedding_matrix():
    """已入库（ready）且有向量的块的矩阵与块 id 列表；无向量时返回 (None, [])。"""
    global _VEC_CACHE
    import numpy as np

    with _LOCK:
        row = _connect().execute(
            "SELECT COUNT(*), COALESCE(MAX(c.id), 0) FROM kb_chunks c"
            " JOIN kb_documents d ON d.id = c.doc_id"
            " WHERE d.status = 'ready' AND c.embedding IS NOT NULL"
        ).fetchone()
        version = (row[0], row[1])
        if _VEC_CACHE is not None and _VEC_CACHE[0] == version:
            return _VEC_CACHE[1], _VEC_CACHE[2]
        rows = _connect().execute(
            "SELECT c.id, c.embedding FROM kb_chunks c"
            " JOIN kb_documents d ON d.id = c.doc_id"
            " WHERE d.status = 'ready' AND c.embedding IS NOT NULL"
        ).fetchall()
    if not rows:
        return None, []
    ids = [r["id"] for r in rows]
    matrix = np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
    _VEC_CACHE = (version, matrix, ids)
    return matrix, ids


def search_kb_chunks(queries: list[str], vectors: list | None,
                     vec_min: float, cont_min: float, top_k: int) -> list[dict]:
    """混合检索：向量相似度与词面包含度分别过闸，并集入围，综合分排序。

    queries 是一条或多条查询文本，vectors 是对应的查询向量（可为 None，
    表示嵌入模型不可用，只用词面）。每块的入围条件为向量 ≥ vec_min 或
    包含度 ≥ cont_min；排序分取两者较大值。
    """
    from app.store.similarity import containment

    with _LOCK:
        rows = _connect().execute(
            "SELECT c.id, c.doc_id, c.seq, c.kind, c.q_from, c.q_to, c.title, c.text,"
            " d.filename, d.doc_kind FROM kb_chunks c"
            " JOIN kb_documents d ON d.id = c.doc_id WHERE d.status = 'ready'"
        ).fetchall()
    matrix, ids = _embedding_matrix()
    sims_by_chunk: dict[int, float] = {}
    if vectors and matrix is not None:
        import numpy as np

        score_matrix = np.stack(vectors) @ matrix.T
        best = score_matrix.max(axis=0)
        sims_by_chunk = {cid: float(s) for cid, s in zip(ids, best)}
    scored: list[tuple[float, dict]] = []
    for row in rows:
        cont = max((containment(q, row["text"]) for q in queries), default=0.0)
        vec = sims_by_chunk.get(row["id"], 0.0)
        if vec < vec_min and cont < cont_min:
            continue
        item = dict(row)
        item["vec_score"] = round(vec, 3)
        item["cont_score"] = round(cont, 3)
        item["score"] = round(max(vec, cont), 3)
        scored.append((item["score"], item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["doc_id"], pair[1]["seq"]))
    return [item for _, item in scored[:top_k]]


def find_kb_answer_chunks(answer_doc_id: str, number: int) -> list[dict]:
    """答案文档里题号范围覆盖 number 的块，按序返回。"""
    with _LOCK:
        rows = _connect().execute(
            "SELECT seq, q_from, q_to, title, text FROM kb_chunks"
            " WHERE doc_id = ? AND kind = 'answer'"
            " AND q_from IS NOT NULL AND q_from <= ? AND q_to >= ? ORDER BY seq",
            (answer_doc_id, number, number),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_interrupted_kb_documents() -> None:
    """服务重启时把遗留的解析中/建索引中文档统一标记失败，避免状态悬空。"""
    with _LOCK:
        conn = _connect()
        conn.execute(
            "UPDATE kb_documents SET status = 'failed', error = '服务重启中断处理'"
            " WHERE status IN ('pending', 'parsing', 'indexing')"
        )
        conn.commit()

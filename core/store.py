"""
会话持久化存储 — SQLite 实现
替代原 JSON 全量写入方案（二.3）：
— 零配置、无需外部服务
— 增量写入（仅追加新消息），降低大会话量下的 IO 开销
— 写操作加锁，避免多 Tab 并发导致的数据丢失
— 支持按时间排序等高效查询
表结构：
  sessions(id, user_id, title, created_at, updated_at)
  messages(id, session_id, seq, role, content, created_at)
  user_meta(user_id, current_sid)
"""
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from travel_assistant.config import SESSION_DIR

logger = logging.getLogger(__name__)

DB_PATH: Path = SESSION_DIR / "sessions.db"

_lock = threading.Lock()
_conn: Optional[sqlite3.Connection] = None


def _get_conn() -> sqlite3.Connection:
    """获取单例连接（WAL 模式，允许跨线程使用，写操作另行加锁）。"""
    global _conn
    if _conn is None:
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _init_schema(_conn)
        logger.info("会话 SQLite 已初始化: %s", DB_PATH)
    return _conn


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS sessions (
            id          TEXT PRIMARY KEY,
            user_id     TEXT NOT NULL,
            title       TEXT NOT NULL DEFAULT '新对话',
            created_at  REAL NOT NULL,
            updated_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id, updated_at);

        CREATE TABLE IF NOT EXISTS messages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            seq         INTEGER NOT NULL,
            role        TEXT NOT NULL,
            content     TEXT NOT NULL,
            created_at  REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, seq);

        CREATE TABLE IF NOT EXISTS user_meta (
            user_id     TEXT PRIMARY KEY,
            current_sid TEXT
        );
        """
    )
    conn.commit()


# ====================== 写操作 ======================
def upsert_session(user_id: str, sid: str, title: str) -> None:
    conn = _get_conn()
    now = time.time()
    with _lock:
        conn.execute(
            """
            INSERT INTO sessions(id, user_id, title, created_at, updated_at)
            VALUES(?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at
            """,
            (sid, user_id, title or "新对话", now, now),
        )
        conn.commit()


def message_count(sid: str) -> int:
    conn = _get_conn()
    row = conn.execute(
        "SELECT COUNT(*) AS c FROM messages WHERE session_id=?", (sid,)
    ).fetchone()
    return int(row["c"]) if row else 0


def append_messages(sid: str, messages: List[Dict], start_seq: int) -> None:
    """增量追加消息（messages 为 {role, content} 列表）。"""
    if not messages:
        return
    conn = _get_conn()
    now = time.time()
    rows = [
        (sid, start_seq + i, m.get("role", ""), str(m.get("content") or ""), now)
        for i, m in enumerate(messages)
    ]
    with _lock:
        conn.executemany(
            "INSERT INTO messages(session_id, seq, role, content, created_at) VALUES(?,?,?,?,?)",
            rows,
        )
        conn.execute("UPDATE sessions SET updated_at=? WHERE id=?", (now, sid))
        conn.commit()


def sync_session(user_id: str, sid: str, title: str, history: List[Dict]) -> None:
    """
    将内存会话同步到 SQLite：upsert 标题 + 仅追加尚未持久化的新消息。
    避免每次全量重写整个会话。
    """
    upsert_session(user_id, sid, title)
    stored = message_count(sid)
    if len(history) > stored:
        append_messages(sid, history[stored:], start_seq=stored)


def set_current_sid(user_id: str, sid: Optional[str]) -> None:
    conn = _get_conn()
    with _lock:
        conn.execute(
            """
            INSERT INTO user_meta(user_id, current_sid) VALUES(?,?)
            ON CONFLICT(user_id) DO UPDATE SET current_sid=excluded.current_sid
            """,
            (user_id, sid),
        )
        conn.commit()


# ====================== 读操作 ======================
def get_current_sid(user_id: str) -> Optional[str]:
    conn = _get_conn()
    row = conn.execute(
        "SELECT current_sid FROM user_meta WHERE user_id=?", (user_id,)
    ).fetchone()
    return row["current_sid"] if row and row["current_sid"] else None


def load_user_sessions(user_id: str) -> Dict[str, Dict]:
    """加载用户的全部会话，返回 {sid: {title, history:[{role,content}]}}（按更新时间）。"""
    conn = _get_conn()
    sessions: Dict[str, Dict] = {}
    for s in conn.execute(
        "SELECT id, title FROM sessions WHERE user_id=? ORDER BY updated_at ASC",
        (user_id,),
    ).fetchall():
        sessions[s["id"]] = {"title": s["title"], "history": []}
    if sessions:
        placeholders = ",".join("?" for _ in sessions)
        for m in conn.execute(
            f"SELECT session_id, role, content FROM messages "
            f"WHERE session_id IN ({placeholders}) ORDER BY session_id, seq ASC",
            tuple(sessions.keys()),
        ).fetchall():
            sessions[m["session_id"]]["history"].append(
                {"role": m["role"], "content": m["content"]}
            )
    return sessions


def user_has_sessions(user_id: str) -> bool:
    conn = _get_conn()
    row = conn.execute(
        "SELECT 1 FROM sessions WHERE user_id=? LIMIT 1", (user_id,)
    ).fetchone()
    return row is not None

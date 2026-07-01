"""
会话管理
— 多用户会话持久化（SQLite，二.3）：增量写入 + 并发安全
— 创建/切换/新建对话
— 共享单一轻量 Agent 实例（二.4），会话仅保存 messages 历史
— 首次加载时自动迁移旧版 JSON 会话文件
"""
import json
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from travel_assistant.config import DEFAULT_USER_ID, SESSION_DIR
from travel_assistant.core.agent import Agent
from travel_assistant.core.app_state import get_state
from travel_assistant.core import store

logger = logging.getLogger(__name__)

# 共享单一 Agent 实例：Agent 仅持有全局 llm/mcp 引用，无需每会话新建（二.4）
_shared_agent = Agent()


def _legacy_session_file(user_id: str) -> Path:
    """旧版 JSON 会话文件路径（用于一次性迁移）。"""
    safe = "".join(
        c if c.isalnum() or c in ("-", "_") else "_" for c in (user_id or "unknown")
    )
    return SESSION_DIR / f"{safe[:64]}.json"


def _new_session_id() -> str:
    return f"chat_{int(time.time())}"


def save_sessions_to_disk():
    """将当前用户的所有会话增量同步到 SQLite。"""
    state = get_state()
    uid = state.active_user_id
    try:
        for sid, info in state.sessions.items():
            store.sync_session(
                uid, sid, info.get("title", "新对话"), info.get("history", [])
            )
        store.set_current_sid(uid, state.current_sid)
        logger.debug("会话已保存: user=%s", uid)
    except Exception:
        logger.warning("保存会话失败", exc_info=True)


def init_session():
    """初始化一个新的默认会话。"""
    state = get_state()
    sid = _new_session_id()
    state.sessions[sid] = {
        "title": "新对话",
        "history": [],
        "agent": _shared_agent,
    }
    state.current_sid = sid
    logger.info("新会话已创建: %s", sid)


def _migrate_legacy_json(uid: str) -> bool:
    """若存在旧版 JSON 会话文件且 SQLite 中尚无该用户数据，则导入。返回是否迁移。"""
    fp = _legacy_session_file(uid)
    if not fp.exists():
        return False
    try:
        raw = json.loads(fp.read_text(encoding="utf-8"))
        loaded = raw.get("sessions", {}) if isinstance(raw, dict) else {}
        for sid, info in loaded.items():
            history = info.get("history", []) or []
            store.sync_session(uid, sid, info.get("title", "新对话"), history)
        current = raw.get("current_sid")
        if current:
            store.set_current_sid(uid, current)
        # 迁移成功后重命名旧文件，避免重复导入
        fp.rename(fp.with_suffix(".json.migrated"))
        logger.info("已从旧版 JSON 迁移用户 %s 的 %d 个会话", uid, len(loaded))
        return True
    except Exception:
        logger.error("旧版 JSON 会话迁移失败: %s", fp, exc_info=True)
        return False


def load_sessions_for_user(user_id: str):
    """加载指定用户的所有会话，并设置为当前活跃用户。"""
    state = get_state()
    uid = (user_id or DEFAULT_USER_ID).strip() or DEFAULT_USER_ID
    state.active_user_id = uid

    try:
        if not store.user_has_sessions(uid):
            _migrate_legacy_json(uid)

        loaded = store.load_user_sessions(uid)
        state.sessions = {
            sid: {
                "title": info["title"],
                "history": info["history"],
                "agent": _shared_agent,
            }
            for sid, info in loaded.items()
        }
        state.current_sid = store.get_current_sid(uid)
        if not state.current_sid or state.current_sid not in state.sessions:
            state.current_sid = next(iter(state.sessions.keys()), None)
        if not state.current_sid:
            init_session()
        save_sessions_to_disk()
        logger.info("已加载用户 %s 的 %d 个会话", uid, len(state.sessions))
    except Exception:
        # 加载失败不静默覆盖：保留库中数据，仅在内存中开一个新会话
        logger.error("加载会话失败，开启临时新会话（数据库数据保留）", exc_info=True)
        state.sessions.clear()
        state.current_sid = None
        init_session()


def new_chat() -> Tuple[List[Tuple[str, str]], List]:
    """创建新对话，返回 (选项列表, 空历史)。"""
    state = get_state()
    sid = _new_session_id()
    state.sessions[sid] = {
        "title": "新对话",
        "history": [],
        "agent": _shared_agent,
    }
    state.current_sid = sid
    save_sessions_to_disk()
    logger.info("新建对话: %s", sid)
    return get_session_options(), []


def switch_chat(sid: str) -> List[Dict]:
    """切换到指定会话，返回历史记录。"""
    state = get_state()
    state.current_sid = sid
    store.set_current_sid(state.active_user_id, sid)
    hist = state.sessions.get(sid, {}).get("history", [])
    logger.debug("切换到会话: %s (历史 %d 条)", sid, len(hist))
    return hist


def get_session_options() -> List[Tuple[str, str]]:
    """返回 (title, sid) 列表，供 UI 下拉使用。"""
    state = get_state()
    return [
        (info.get("title", "新对话"), sid)
        for sid, info in state.sessions.items()
    ]

"""
全局状态单例 — 统一管理所有模块级可变状态
优化：消除散落的 global 变量
"""
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class AppState:
    """应用全局状态容器。单例，通过 get_state() 获取。"""

    # ---------- 认证 ----------
    active_user_id: str = "user_001"

    # ---------- 会话 ----------
    sessions: Dict[str, Dict] = field(default_factory=dict)
    current_sid: Optional[str] = None

    # ---------- LLM 取消控制 ----------
    cancel_session: Any = None  # requests.Session or None（非流式请求）
    cancel_response: Any = None  # requests.Response or None（流式请求，关闭即中断）
    stop_requested: bool = False  # 用户点了停止：Agent 在工具/轮次边界检测后中断

    # ---------- Token 用量统计（四.4 成本追踪） ----------
    token_usage: Dict[str, int] = field(
        default_factory=lambda: {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "requests": 0,
        }
    )

    # ---------- mem0 ----------
    _mem0_instance: Any = field(default=None, repr=False)

    # ---------- Amadeus Token ----------
    amadeus_token: Optional[str] = None
    amadeus_token_expire_ts: float = 0.0

    # ---------- 12306 站名缓存 ----------
    station_cache: Optional[Dict[str, str]] = None

    # ---------- FAISS 缓存 ----------
    faiss_db_cache: Any = field(default=None, repr=False)
    faiss_db_mtime: float = 0.0


_state: Optional[AppState] = None


def get_state() -> AppState:
    """获取全局状态单例。"""
    global _state
    if _state is None:
        _state = AppState()
        logger.debug("AppState 单例已初始化")
    return _state


def reset_state():
    """重置全局状态（用于测试/登出）。"""
    global _state
    old = _state
    _state = AppState()
    if old:
        logger.info("AppState 已重置")
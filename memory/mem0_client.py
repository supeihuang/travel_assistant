"""
mem0 长期记忆客户端
优化：
— 延迟初始化避免启动时卡死
— 搜索结果 TTL 缓存（60秒过期），减少重复查询
"""
import logging
import time
from datetime import datetime
from typing import Optional

from travel_assistant.config import (
    MEM0_AGENT_ID,
    MEM0_COLLECTION_NAME,
    MEM0_DB_PATH,
    MODEL_NAME,
    QWAN_API_KEY,
    QWAN_BASE_URL,
)
from travel_assistant.core.app_state import get_state
from travel_assistant.core.embeddings import embeddings

logger = logging.getLogger(__name__)

# 可选依赖
try:
    from mem0 import Memory

    _MEM0_AVAILABLE = True
except Exception:
    logger.warning("mem0 未安装，长期记忆功能不可用")
    Memory = None  # type: ignore
    _MEM0_AVAILABLE = False


# ====================== TTL 缓存 ======================
try:
    from cachetools import TTLCache  # 首选成熟实现
except Exception:
    TTLCache = None  # type: ignore


class _SimpleTTLCache:
    """
    cachetools 不可用时的最小 TTL 缓存（基于 time + dict）。
    每次读写时惰性清理过期项，避免普通 dict 永不过期导致的内存泄漏。
    """

    def __init__(self, maxsize: int = 128, ttl: float = 60.0):
        self.maxsize = maxsize
        self.ttl = ttl
        self._data: dict = {}  # key -> (value, expire_ts)

    def _purge(self) -> None:
        now = time.time()
        expired = [k for k, (_, exp) in self._data.items() if exp <= now]
        for k in expired:
            self._data.pop(k, None)

    def get(self, key, default=None):
        item = self._data.get(key)
        if item is None:
            return default
        value, exp = item
        if exp <= time.time():
            self._data.pop(key, None)
            return default
        return value

    def __setitem__(self, key, value):
        self._purge()
        if len(self._data) >= self.maxsize:
            # 简单淘汰：移除最早过期的一项
            oldest = min(self._data.items(), key=lambda kv: kv[1][1])[0]
            self._data.pop(oldest, None)
        self._data[key] = (value, time.time() + self.ttl)

    def __delitem__(self, key):
        self._data.pop(key, None)

    def keys(self):
        self._purge()
        return list(self._data.keys())


# 统一缓存接口：最多 128 条，60 秒过期。无论 cachetools 是否可用都具备过期能力。
if TTLCache is not None:
    _search_cache = TTLCache(maxsize=128, ttl=60)
else:
    _search_cache = _SimpleTTLCache(maxsize=128, ttl=60)


def _get_mem0():
    """延迟初始化 mem0 —— 避免启动时 ChromaDB 锁库导致整个应用卡死。"""
    state = get_state()
    if state._mem0_instance is not None:
        return state._mem0_instance if state._mem0_instance is not False else None

    if Memory is None:
        state._mem0_instance = False
        return None

    try:
        config = {
            "vector_store": {
                "provider": "chroma",
                "config": {
                    "collection_name": MEM0_COLLECTION_NAME,
                    "path": MEM0_DB_PATH,
                },
            },
            "embedder": {
                "provider": "langchain",
                "config": {"model": embeddings},
            },
            "llm": {
                "provider": "openai",
                "config": {
                    "model": MODEL_NAME,
                    "api_key": QWAN_API_KEY,
                    "openai_base_url": QWAN_BASE_URL,
                    "temperature": 0.1,
                },
            },
        }
        state._mem0_instance = Memory.from_config(config)
        logger.info("mem0 初始化成功")
    except Exception:
        logger.warning("mem0 初始化失败，长期记忆功能不可用", exc_info=True)
        state._mem0_instance = False

    return state._mem0_instance if state._mem0_instance is not False else None


def mem0_search_text(user_id: str, query: str, top_k: int = 5) -> str:
    """搜索 mem0 长期记忆，返回格式化文本。带 60 秒 TTL 缓存。"""
    cache_key = f"{user_id}:{query}:{top_k}"
    cached = _search_cache.get(cache_key)
    if cached is not None:
        logger.debug("mem0 命中缓存: user=%s", user_id)
        return cached

    mem = _get_mem0()
    if mem is None:
        return ""

    try:
        res = mem.search(query, user_id=user_id, limit=int(top_k))
        results = res.get("results") if isinstance(res, dict) else res
        if not results:
            result = ""
        else:
            lines = []
            for i, r in enumerate(results[: int(top_k)], 1):
                if isinstance(r, dict):
                    text = r.get("memory") or r.get("text") or ""
                    score = r.get("score")
                    lines.append(
                        f"{i}. {text}"
                        + (f" (score={score})" if score is not None else "")
                    )
                else:
                    lines.append(f"{i}. {str(r)}")
            result = "\n".join(lines).strip()

        _search_cache[cache_key] = result
        return result
    except Exception:
        logger.warning("mem0 搜索失败: user=%s", user_id, exc_info=True)
        return ""


def mem0_add_turn(user_id: str, run_id: str, user_text: str, assistant_text: str):
    """
    将一轮对话存入 mem0 长期记忆。
    优先 infer=True 让 mem0 智能抽取关键事实（mem0 的核心价值）；
    若推理失败（如 LLM 不可用）则回退 infer=False 原样存储，保证不丢数据。
    """
    mem = _get_mem0()
    if mem is None:
        return

    messages = [
        {"role": "user", "content": user_text},
        {"role": "assistant", "content": assistant_text},
    ]
    metadata = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "app": "travel_assistant",
    }

    def _add(infer: bool):
        mem.add(
            messages,
            user_id=user_id,
            agent_id=MEM0_AGENT_ID,
            run_id=run_id,
            metadata=metadata,
            infer=infer,
        )

    try:
        try:
            _add(infer=True)
        except Exception:
            logger.info("mem0 智能抽取(infer=True)失败，回退原样存储(infer=False)", exc_info=True)
            _add(infer=False)
        # 写入后清除该用户相关缓存
        for key in list(_search_cache.keys()):
            if key.startswith(f"{user_id}:"):
                del _search_cache[key]
        logger.debug("mem0 已写入: user=%s, run=%s", user_id, run_id)
    except Exception:
        logger.warning("mem0 写入失败: user=%s", user_id, exc_info=True)
"""
轻量线程安全 TTL 缓存
— 给高德 POI / 聚合机票 / 联网攻略等外部查询提速并省配额，
  避免「目的地下拉每变一次就重复打 API」「同一查询反复消耗聚合免费次数」。
不引入新依赖，模块级单例。
"""
import json
import threading
import time
from typing import Any, Optional

_lock = threading.Lock()
_store: dict = {}  # key -> (value, expire_ts)
_MAX = 512


def make_key(prefix: str, params) -> str:
    """用前缀 + 稳定序列化的参数生成缓存键。"""
    try:
        body = json.dumps(params, sort_keys=True, ensure_ascii=False)
    except Exception:
        body = str(params)
    return f"{prefix}:{body}"


def cache_get(key: str) -> Optional[Any]:
    with _lock:
        item = _store.get(key)
        if not item:
            return None
        value, exp = item
        if exp <= time.time():
            _store.pop(key, None)
            return None
        return value


def cache_set(key: str, value: Any, ttl: float) -> None:
    with _lock:
        if len(_store) >= _MAX:
            # 简单淘汰：移除最早过期的一项
            oldest = min(_store.items(), key=lambda kv: kv[1][1])[0]
            _store.pop(oldest, None)
        _store[key] = (value, time.time() + ttl)

"""
LLM 客户端 — QwenLLM
优化：
— 模块级 requests.Session 复用 TCP 连接池（省去重复 TLS 握手，三.2）
— 指数退避重试 + 尊重 Retry-After 头（三.3）
— 流式输出 chat_stream()（SSE 解析，三.1）
— Token 用量统计（解析 usage，累计到 AppState，四.4）
— 支持强制中断（非流式关连接池 / 流式关 Response）
"""
import json
import logging
import time
from typing import Any, Dict, Iterator, List, Optional

import requests

from travel_assistant.config import (
    QWAN_API_KEY,
    QWAN_BASE_URL,
    QWAN_CONNECT_TIMEOUT,
    QWAN_MAX_RETRIES,
    QWAN_READ_TIMEOUT,
    MODEL_NAME,
)
from travel_assistant.core.app_state import get_state

logger = logging.getLogger(__name__)

# 可重试的 HTTP 状态码
_RETRY_CODES = {408, 425, 429, 500, 502, 503, 504}

# 模块级 Session：复用连接池，避免每次请求重新建立 TCP/TLS 连接
_SESSION = requests.Session()


def _backoff_delay(attempt: int, retry_after: Optional[str] = None) -> float:
    """指数退避：2^attempt 秒，封顶 30s。若服务端给出 Retry-After 则优先采用。"""
    if retry_after:
        try:
            return min(float(retry_after), 60.0)
        except (TypeError, ValueError):
            pass
    return float(min(2 ** attempt, 30))


def _record_usage(usage: Optional[Dict]) -> None:
    """累计 token 用量到全局状态（用于成本追踪）。"""
    if not usage:
        return
    tu = get_state().token_usage
    tu["prompt_tokens"] += int(usage.get("prompt_tokens", 0) or 0)
    tu["completion_tokens"] += int(usage.get("completion_tokens", 0) or 0)
    tu["total_tokens"] += int(
        usage.get("total_tokens", 0)
        or (usage.get("prompt_tokens", 0) or 0) + (usage.get("completion_tokens", 0) or 0)
    )
    tu["requests"] += 1


class QwenLLM:
    """Qwen / DeepSeek / OpenAI 兼容 API 客户端。"""

    def __init__(
        self,
        api_key: str = "",
        model: str = MODEL_NAME,
        base_url: str = QWAN_BASE_URL,
    ):
        self.api_key = api_key or QWAN_API_KEY
        self.model = model
        self.url = f"{base_url.rstrip('/')}/chat/completions"

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _payload(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]],
        temperature: float,
        stream: bool,
    ) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            # 不设 max_tokens 时 API 默认上限偏小，长行程会被截断/模型主动省略成
            # “后续X天按相同格式展开”。给足额度，让多天行程能完整写完。
            "max_tokens": 8000,
        }
        if tools:
            data["tools"] = tools
            data["tool_choice"] = "auto"
        if stream:
            data["stream"] = True
            # 要求在流末尾返回 usage，便于统计 token
            data["stream_options"] = {"include_usage": True}
        return data

    def chat(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
        temperature: float = 0.1,
    ) -> Dict[str, Any]:
        """发送同步 chat completion 请求，带指数退避重试。"""
        state = get_state()
        data = self._payload(messages, tools, temperature, stream=False)

        for attempt in range(QWAN_MAX_RETRIES + 1):
            state.cancel_session = _SESSION
            try:
                resp = _SESSION.post(
                    self.url,
                    headers=self._headers(),
                    json=data,
                    timeout=(QWAN_CONNECT_TIMEOUT, QWAN_READ_TIMEOUT),
                )
                if resp.status_code == 200:
                    j = resp.json()
                    _record_usage(j.get("usage"))
                    return j

                if resp.status_code in _RETRY_CODES and attempt < QWAN_MAX_RETRIES:
                    delay = _backoff_delay(attempt, resp.headers.get("Retry-After"))
                    logger.warning(
                        "LLM 请求 HTTP %d，第 %d/%d 次重试，等待 %.1fs",
                        resp.status_code,
                        attempt + 1,
                        QWAN_MAX_RETRIES,
                        delay,
                    )
                    time.sleep(delay)
                    continue

                raise Exception(
                    f"API 调用失败：HTTP {resp.status_code} - {resp.text[:300]}"
                )

            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
                if attempt < QWAN_MAX_RETRIES and "cancel" not in str(e).lower():
                    delay = _backoff_delay(attempt)
                    logger.warning(
                        "LLM 请求超时/连接错误，第 %d/%d 次重试，等待 %.1fs: %s",
                        attempt + 1,
                        QWAN_MAX_RETRIES,
                        delay,
                        e,
                    )
                    time.sleep(delay)
                    continue
                raise
            finally:
                state.cancel_session = None

        raise Exception("API 调用失败：已达最大重试次数")

    def chat_stream(
        self,
        messages: List[Dict],
        tools: Optional[List[Dict]] = None,
        temperature: float = 0.1,
    ) -> Iterator[Dict]:
        """
        流式 chat completion，逐块产出 OpenAI SSE 的 choice 对象
        （含 delta.content / delta.tool_calls / finish_reason）。
        usage 在流末尾返回时会被累计统计。
        """
        state = get_state()
        data = self._payload(messages, tools, temperature, stream=True)
        resp = _SESSION.post(
            self.url,
            headers=self._headers(),
            json=data,
            stream=True,
            timeout=(QWAN_CONNECT_TIMEOUT, QWAN_READ_TIMEOUT),
        )
        state.cancel_response = resp
        # SSE 流 Content-Type 多不含 charset，requests 会默认 ISO-8859-1 解码导致中文乱码；
        # 这里显式按 UTF-8 解码每一行，避免 decode_unicode=True 的编码陷阱。
        resp.encoding = "utf-8"
        try:
            if resp.status_code != 200:
                raise Exception(
                    f"API 调用失败：HTTP {resp.status_code} - {resp.text[:300]}"
                )
            for raw in resp.iter_lines(decode_unicode=False):
                if not raw:
                    continue
                line = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else raw
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    _record_usage(chunk.get("usage"))
                    choices = chunk.get("choices") or []
                    if choices:
                        yield choices[0]
        finally:
            try:
                resp.close()
            except Exception:
                pass
            state.cancel_response = None


def force_stop_llm():
    """强制停止正在进行的 LLM 请求。

    — 流式：关闭 Response，iter_lines 立即抛错退出。
    — 非流式：清空共享 Session 的连接池，阻断在途请求（Session 之后仍可复用）。
    """
    state = get_state()
    resp = state.cancel_response
    if resp is not None:
        try:
            resp.close()
        except Exception:
            logger.debug("关闭流式 Response 出错", exc_info=True)
        state.cancel_response = None
        logger.info("LLM 流式请求已被强制中断")
        return

    session = state.cancel_session
    if session is None:
        return
    try:
        for adapter in session.adapters.values():
            pool = getattr(adapter, "poolmanager", None)
            if pool is not None:
                pool.clear()
    except Exception:
        logger.debug("关闭 LLM 连接时出错", exc_info=True)
    state.cancel_session = None
    logger.info("LLM 请求已被强制中断")


# 全局 LLM 实例
llm = QwenLLM()

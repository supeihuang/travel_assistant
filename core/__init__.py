"""core 包公开 API。

显式声明对外接口，避免外部直接依赖内部实现细节。
"""
from travel_assistant.core.app_state import AppState, get_state, reset_state
from travel_assistant.core.auth import (
    change_password,
    login_user,
    register_user,
)
from travel_assistant.core.embeddings import (
    SiliconFlowEmbeddings,
    embeddings,
)
from travel_assistant.core.llm_client import QwenLLM, force_stop_llm, llm
from travel_assistant.core.agent import Agent

__all__ = [
    # 状态
    "AppState",
    "get_state",
    "reset_state",
    # 认证
    "login_user",
    "register_user",
    "change_password",
    # Embedding
    "SiliconFlowEmbeddings",
    "embeddings",
    # LLM / Agent
    "QwenLLM",
    "llm",
    "force_stop_llm",
    "Agent",
]

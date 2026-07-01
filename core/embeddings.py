"""
Embedding 模型封装
基于 SiliconFlow / OpenAI 兼容 API

设计：embed_documents / embed_query 为完全自定义实现，不依赖 langchain
任何功能，因此用 typing.Protocol 声明接口契约，避免对 langchain_core 的
无效依赖（即便未安装也能正常工作）。该实现与 langchain 的 Embeddings
接口鸭子兼容，可直接传给需要 langchain Embeddings 的组件（如 FAISS）。
"""
import logging
from typing import List

import requests

from travel_assistant.config import QWAN_API_KEY, EMBED_MODEL, QWAN_BASE_URL

logger = logging.getLogger(__name__)

# 继承 langchain 的 Embeddings 基类：否则 FAISS 会把本对象当成「可调用函数」，
# 检索时执行 embedding_function(text) 报 'object is not callable'。
try:
    from langchain_core.embeddings import Embeddings as _BaseEmbeddings
except Exception:  # langchain 未安装时退化为普通类（仅在不使用 RAG 时）
    _BaseEmbeddings = object


class SiliconFlowEmbeddings(_BaseEmbeddings):
    """SiliconFlow BGE-M3 / 其他 OpenAI 兼容 Embedding API。"""

    def __init__(self, api_key: str = "", model: str = EMBED_MODEL, base_url: str = QWAN_BASE_URL):
        self.api_key = api_key or QWAN_API_KEY
        self.model = model
        self.base_url = base_url.rstrip("/")

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        url = f"{self.base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = {"model": self.model, "input": texts}
        try:
            resp = requests.post(url, headers=headers, json=data, timeout=30)
            resp.raise_for_status()
            return [item["embedding"] for item in resp.json()["data"]]
        except Exception:
            logger.warning("Embedding 请求失败，返回零向量", exc_info=True)
            raise

    def embed_query(self, text: str) -> List[float]:
        return self.embed_documents([text])[0]


# 全局 Embedding 实例（所有模块共用）
embeddings = SiliconFlowEmbeddings()
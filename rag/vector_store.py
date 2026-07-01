"""
向量库管理
优化：FAISS 单例 + mtime 缓存，避免每次检索重新加载（性能提升 10-50x）
安全：FAISS 加载需 pickle 反序列化（allow_dangerous_deserialization=True），
      为防止索引文件被恶意替换导致 RCE，构建时写入 SHA256 清单，
      加载前先校验完整性，校验失败则拒绝反序列化。
"""
import hashlib
import json
import logging
import os
import shutil
from typing import List, Optional

from travel_assistant.config import VECTOR_DB_PATH
from travel_assistant.core.app_state import get_state
from travel_assistant.core.embeddings import embeddings
from travel_assistant.rag.parser import extract_text_from_file

logger = logging.getLogger(__name__)

# 可选依赖
try:
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from langchain_community.vectorstores import FAISS
    from langchain_core.documents import Document

    _FAISS_AVAILABLE = True
except Exception:
    logger.warning("LangChain/FAISS 未安装，RAG 功能不可用")
    RecursiveCharacterTextSplitter = None  # type: ignore
    FAISS = None  # type: ignore
    Document = None  # type: ignore
    _FAISS_AVAILABLE = False


# 参与完整性校验的索引文件
_INDEX_FILES = ("index.faiss", "index.pkl")
_MANIFEST_NAME = "index.manifest.json"


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _compute_manifest() -> dict:
    """计算当前索引文件的 SHA256 清单。"""
    return {
        name: _sha256_file(os.path.join(VECTOR_DB_PATH, name))
        for name in _INDEX_FILES
        if os.path.exists(os.path.join(VECTOR_DB_PATH, name))
    }


def _write_manifest() -> None:
    """构建索引后写入完整性清单。"""
    manifest_path = os.path.join(VECTOR_DB_PATH, _MANIFEST_NAME)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(_compute_manifest(), f, indent=2)
    logger.info("FAISS 完整性清单已写入: %s", manifest_path)


def _verify_integrity() -> bool:
    """
    校验索引文件是否与清单一致。
    — 清单存在：逐文件比对 SHA256，任一不符即判定被篡改，拒绝加载。
    — 清单缺失（如旧版本构建的索引）：信任当前文件并生成清单（TOFU），仅警告。
    """
    manifest_path = os.path.join(VECTOR_DB_PATH, _MANIFEST_NAME)
    if not os.path.exists(manifest_path):
        logger.warning(
            "FAISS 完整性清单缺失，按首次信任(TOFU)处理并生成清单；"
            "后续若文件被篡改将被检测到。"
        )
        try:
            _write_manifest()
        except Exception:
            logger.error("生成 FAISS 完整性清单失败", exc_info=True)
        return True

    try:
        with open(manifest_path, "r", encoding="utf-8") as f:
            expected = json.load(f)
    except Exception:
        logger.error("FAISS 完整性清单无法解析，拒绝加载", exc_info=True)
        return False

    actual = _compute_manifest()
    for name in _INDEX_FILES:
        if expected.get(name) != actual.get(name):
            logger.error(
                "FAISS 索引文件 %s 完整性校验失败（可能被篡改），拒绝反序列化。", name
            )
            return False
    return True


def _get_faiss_db():
    """
    获取 FAISS 向量库实例（带缓存）。
    仅在索引文件被更新时重新加载，加载前强制完整性校验。
    """
    if not _FAISS_AVAILABLE:
        return None

    state = get_state()
    idx_path = os.path.join(VECTOR_DB_PATH, "index.faiss")
    if not os.path.exists(idx_path):
        return None

    mtime = os.path.getmtime(idx_path)
    if state.faiss_db_cache is not None and mtime <= state.faiss_db_mtime:
        return state.faiss_db_cache

    # 反序列化前先校验完整性，防止被替换的 pkl 触发任意代码执行
    if not _verify_integrity():
        return None

    try:
        db = FAISS.load_local(
            VECTOR_DB_PATH,
            embeddings,
            allow_dangerous_deserialization=True,
        )
        state.faiss_db_cache = db
        state.faiss_db_mtime = mtime
        logger.info("FAISS 向量库已加载（%d 条向量）", db.index.ntotal)
        return db
    except Exception:
        logger.error("FAISS 向量库加载失败", exc_info=True)
        return None


def build_faiss_db(
    files: List,
    chunk_size: int = 500,
    chunk_overlap: int = 50,
) -> str:
    """构建/重建 FAISS 向量库。"""
    if not _FAISS_AVAILABLE:
        return "❌ 未安装 LangChain/FAISS 相关依赖"

    try:
        if not files:
            return "❌ 未选择文件"

        docs = []
        errors = []
        for f in files:
            content, err = extract_text_from_file(f.name)
            if err:
                errors.append(f"{os.path.basename(f.name)}：{err}")
                continue
            if not content.strip():
                errors.append(f"{os.path.basename(f.name)}：解析结果为空")
                continue
            docs.append({"page_content": content, "metadata": {"source": f.name}})

        if not docs:
            tips = (
                "\n".join([f"- {e}" for e in errors[:20]]) if errors else ""
            )
            return "❌ 没有成功解析任何文件。" + ("\n" + tips if tips else "")

        chunks: List[Document] = []
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size, chunk_overlap=chunk_overlap
        )
        for doc in docs:
            for s in splitter.split_text(doc["page_content"]):
                chunks.append(
                    Document(page_content=s, metadata=doc["metadata"])
                )

        if os.path.exists(VECTOR_DB_PATH):
            shutil.rmtree(VECTOR_DB_PATH)
        # 重建目录：save_local 在部分 faiss 版本不会自动创建父目录，缺目录会报
        # "could not open .../index.faiss for writing: No such file or directory"
        os.makedirs(VECTOR_DB_PATH, exist_ok=True)

        db = FAISS.from_documents(chunks, embeddings)
        db.save_local(VECTOR_DB_PATH)

        # 写入完整性清单，供下次加载前校验
        _write_manifest()

        # 清除缓存，强制下次检索重新加载
        state = get_state()
        state.faiss_db_cache = None
        state.faiss_db_mtime = 0

        msg = f"✅ 构建成功！文件数：{len(docs)}，分块数：{len(chunks)}"
        if errors:
            msg += "\n\n以下文件未能入库：\n" + "\n".join(
                [f"- {e}" for e in errors[:20]]
            )
        logger.info("FAISS 向量库构建完成：%d 文件, %d 分块", len(docs), len(chunks))
        return msg
    except Exception as e:
        logger.error("向量库构建失败", exc_info=True)
        return f"❌ 构建失败：{str(e)}"


def add_texts_to_db(texts: List[str], source: str = "web",
                    chunk_size: int = 500, chunk_overlap: int = 50) -> int:
    """把若干文本**追加**进 FAISS 知识库（不存在则新建）。返回新增分块数。
    用于「联网导入优秀攻略案例」等增量场景，不影响已有内容。"""
    if not _FAISS_AVAILABLE or not texts:
        return 0
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size, chunk_overlap=chunk_overlap
    )
    docs: List[Document] = []
    for t in texts:
        if not (t and t.strip()):
            continue
        for s in splitter.split_text(t):
            docs.append(Document(page_content=s, metadata={"source": source}))
    if not docs:
        return 0

    os.makedirs(VECTOR_DB_PATH, exist_ok=True)
    idx_path = os.path.join(VECTOR_DB_PATH, "index.faiss")
    try:
        if os.path.exists(idx_path) and _verify_integrity():
            db = FAISS.load_local(
                VECTOR_DB_PATH, embeddings, allow_dangerous_deserialization=True
            )
            db.add_documents(docs)
        else:
            db = FAISS.from_documents(docs, embeddings)
        db.save_local(VECTOR_DB_PATH)
        _write_manifest()
        invalidate_faiss_cache()
        logger.info("已向知识库追加 %d 个分块（来源 %s）", len(docs), source)
        return len(docs)
    except Exception:
        logger.error("向知识库追加文本失败", exc_info=True)
        return 0


def retrieve_context(question: str, top_k: int = 3) -> str:
    """
    从 FAISS 向量库检索相关上下文。
    使用单例缓存，避免重复加载（性能优化重点）。
    """
    db = _get_faiss_db()
    if db is None:
        return ""
    try:
        docs = db.similarity_search(question, k=int(top_k))
        return "\n".join([d.page_content for d in docs])
    except Exception:
        logger.warning("向量检索失败", exc_info=True)
        return ""


def invalidate_faiss_cache():
    """手动清除 FAISS 缓存（外部重建索引后调用）。"""
    state = get_state()
    state.faiss_db_cache = None
    state.faiss_db_mtime = 0
    logger.debug("FAISS 缓存已清除")
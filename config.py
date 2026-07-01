"""
集中配置模块
— 所有敏感配置统一从环境变量 / .env 读取，源码中不再保留任何明文密钥
— 启动时强制校验关键配置（核心 LLM Key 缺失则终止启动）
"""
import logging
import os
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

# 项目根目录（config.py 所在目录）
_PROJECT_ROOT = Path(__file__).resolve().parent


def _load_dotenv() -> None:
    """
    极简 .env 加载器（不依赖 python-dotenv，本机未安装该库）。
    查找顺序：项目目录 -> 上级目录。已存在的真实环境变量优先，不被 .env 覆盖。
    仅解析 KEY=VALUE 行，忽略空行与 # 注释，支持去除值两端引号。
    """
    for candidate in (_PROJECT_ROOT / ".env", _PROJECT_ROOT.parent / ".env"):
        if not candidate.is_file():
            continue
        try:
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                # 真实环境变量优先级最高，不被 .env 覆盖
                os.environ.setdefault(key, value)
            logger.info(".env 已加载: %s", candidate)
        except Exception:
            logger.warning("解析 .env 失败: %s", candidate, exc_info=True)
        break


_load_dotenv()

# ====================== LLM / Embedding ======================
QWAN_API_KEY = os.getenv("QWAN_API_KEY", "")
QWAN_BASE_URL = os.getenv("QWAN_BASE_URL", "https://api.siliconflow.cn/v1")
MODEL_NAME = os.getenv("QWAN_MODEL_NAME", "deepseek-ai/DeepSeek-V3")
EMBED_MODEL = os.getenv("QWAN_EMBED_MODEL", "BAAI/bge-m3")
QWAN_CONNECT_TIMEOUT = float(os.getenv("QWAN_CONNECT_TIMEOUT", "10"))
QWAN_READ_TIMEOUT = float(os.getenv("QWAN_READ_TIMEOUT", "120"))
QWAN_MAX_RETRIES = int(os.getenv("QWAN_MAX_RETRIES", "2"))

# ====================== mem0 长期记忆 ======================
MEM0_DB_PATH = os.getenv("MEM0_DB_PATH", str(_PROJECT_ROOT / "mem0_chroma_db"))
MEM0_COLLECTION_NAME = os.getenv("MEM0_COLLECTION_NAME", "mem0")
MEM0_AGENT_ID = os.getenv("MEM0_AGENT_ID", "gradio-rag-agent")

# ====================== 会话 / 用户 ======================
SESSION_DIR = Path(os.getenv("SESSION_DIR", str(_PROJECT_ROOT.parent / "chat_sessions")))
DEFAULT_USER_ID = os.getenv("DEFAULT_USER_ID", "user_001")
USERS_FILE = Path(os.getenv("USERS_FILE", str(_PROJECT_ROOT.parent / "users.json")))

# ====================== 第三方 API Key ======================
QWEATHER_HOST = os.getenv("QWEATHER_HOST", "https://devapi.qweather.com")
QWEATHER_BEARER_TOKEN = os.getenv("QWEATHER_BEARER_TOKEN", "")
QWEATHER_API_KEY = os.getenv("QWEATHER_API_KEY", "")
AMAP_WEB_KEY = os.getenv("AMAP_WEB_KEY", "")

AMADEUS_BASE_URL = os.getenv("AMADEUS_BASE_URL", "https://test.api.amadeus.com")
AMADEUS_API_KEY = os.getenv("AMADEUS_API_KEY", "")
AMADEUS_API_SECRET = os.getenv("AMADEUS_API_SECRET", "")

# Travelpayouts（Aviasales 机票 / Hotellook 酒店）聚合比价：个人可免费注册
TRAVELPAYOUTS_TOKEN = os.getenv("TRAVELPAYOUTS_TOKEN", "")
TRAVELPAYOUTS_MARKER = os.getenv("TRAVELPAYOUTS_MARKER", "")

# RapidAPI 机票/酒店（替代已下线的 Amadeus 自助门户）：个人注册即用、有免费额度
# 默认对接 sky-scrapper（机票）与 booking-com15（酒店）两个高人气免费列表，
# 若订阅了别的列表，改 HOST 即可（响应字段映射可能需同步微调）。
RAPIDAPI_KEY = os.getenv("RAPIDAPI_KEY", "")
RAPIDAPI_FLIGHT_HOST = os.getenv("RAPIDAPI_FLIGHT_HOST", "sky-scrapper.p.rapidapi.com")
RAPIDAPI_HOTEL_HOST = os.getenv("RAPIDAPI_HOTEL_HOST", "booking-com15.p.rapidapi.com")

# 聚合数据（国内）航班时刻票价：个人手机号注册+实名即可，国内航线数据准
JUHE_FLIGHT_KEY = os.getenv("JUHE_FLIGHT_KEY", "")

# ====================== 缓存 & 向量库 ======================
CACHE_DIR = Path(os.getenv("CACHE_DIR", str(_PROJECT_ROOT / ".cache")))


def _resolve_vector_db_path() -> str:
    """FAISS 的 C++ 文件 I/O 在 Windows 无法处理含中文等非 ASCII 的路径
    （报 'could not open ... index.faiss for writing'）。若项目路径非 ASCII，
    自动把向量库放到 ASCII 的本地应用数据目录，避免读写失败。可用环境变量覆盖。"""
    env = os.getenv("VECTOR_DB_PATH")
    if env:
        return env
    default = str(_PROJECT_ROOT / "faiss_db")
    if os.name == "nt" and not default.isascii():
        base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
        if base.isascii():
            return os.path.join(base, "travel_assistant", "faiss_db")
        return os.path.join(tempfile.gettempdir(), "travel_assistant_faiss_db")
    return default


VECTOR_DB_PATH = _resolve_vector_db_path()


def validate_config() -> None:
    """
    启动时校验配置。
    — 核心 LLM Key（QWAN_API_KEY）缺失则直接终止启动（fail-fast）。
    — 可选功能（地图/天气/航班）的 Key 缺失仅警告，相关工具降级不可用。
    """
    if not QWAN_API_KEY:
        raise RuntimeError(
            "QWAN_API_KEY 未设置：核心 LLM 不可用，应用无法启动。"
            "请在 .env 文件或环境变量中配置 QWAN_API_KEY。"
        )

    logger.info("LLM 模型: %s | Embedding 模型: %s", MODEL_NAME, EMBED_MODEL)

    optional = {
        "AMAP_WEB_KEY（高德地图）": AMAP_WEB_KEY,
        "QWEATHER Key（和风天气）": QWEATHER_API_KEY or QWEATHER_BEARER_TOKEN,
        "AMADEUS（航班/酒店）": AMADEUS_API_KEY and AMADEUS_API_SECRET,
        "TRAVELPAYOUTS（机票/酒店比价）": TRAVELPAYOUTS_TOKEN,
        "RAPIDAPI（机票/酒店比价）": RAPIDAPI_KEY,
        "JUHE（聚合数据·国内航班）": JUHE_FLIGHT_KEY,
    }
    missing = [name for name, value in optional.items() if not value]
    if missing:
        logger.warning(
            "以下可选配置未设置，相关功能将降级不可用：%s。"
            "如需启用请在 .env 中配置。",
            "、".join(missing),
        )
    for name, value in optional.items():
        if value:
            logger.info("%s 已配置 ✓", name)

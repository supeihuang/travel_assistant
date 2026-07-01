"""
工具层共享辅助函数
— 抽取 IATA 城市码映射、Amadeus Token 管理等通用逻辑，
  供 transport.py / hotel.py 等共用，避免模块间循环导入（hotel→transport）。
"""
import logging
import time
from typing import Optional

import requests

from travel_assistant.config import (
    AMADEUS_API_KEY,
    AMADEUS_API_SECRET,
    AMADEUS_BASE_URL,
)
from travel_assistant.core.app_state import get_state

logger = logging.getLogger(__name__)

# ====================== IATA 城市码映射 ======================
_IATA_MAP = {
    # 直辖市 / 一线
    "北京": "PEK", "上海": "SHA", "上海浦东": "PVG", "上海虹桥": "SHA",
    "广州": "CAN", "深圳": "SZX", "天津": "TSN", "重庆": "CKG",
    # 省会 / 主要城市
    "成都": "CTU", "西安": "XIY", "杭州": "HGH", "南京": "NKG",
    "武汉": "WUH", "长沙": "CSX", "昆明": "KMG", "厦门": "XMN",
    "青岛": "TAO", "大连": "DLC", "哈尔滨": "HRB", "三亚": "SYX",
    "南昌": "KHN", "郑州": "CGO", "济南": "TNA", "福州": "FOC",
    "贵阳": "KWE", "太原": "TYN", "合肥": "HFE", "南宁": "NNG",
    "海口": "HAK", "兰州": "LHW", "乌鲁木齐": "URC", "呼和浩特": "HET",
    "银川": "INC", "西宁": "XNN", "拉萨": "LXA", "沈阳": "SHE",
    "长春": "CGQ", "石家庄": "SJW",
    # 旅游 / 二三线
    "温州": "WNZ", "宁波": "NGB", "无锡": "WUX", "珠海": "ZUH",
    "桂林": "KWL", "丽江": "LJG", "张家界": "DYG", "黄山": "TXN",
    "上饶": "JDG", "景德镇": "JDZ", "九江": "JIU", "赣州": "KOW",
    "宜春": "YIC", "衢州": "JUZ", "烟台": "YNT", "威海": "WEH",
    "洛阳": "LYA", "南阳": "NNY", "常州": "CZX", "扬州": "YTY",
    "徐州": "XUZ", "连云港": "LYG", "泉州": "JJN", "晋江": "JJN",
    "湛江": "ZHA", "北海": "BHY", "绵阳": "MIA", "宜昌": "YIH",
    "大理": "DLU", "西双版纳": "JHG", "腾冲": "TCZ", "喀什": "KHG",
    "敦煌": "DNH", "包头": "BAV", "鄂尔多斯": "DSN", "延安": "ENY",
    "潮汕": "SWA", "汕头": "SWA",
}


def _city_to_iata(city: str) -> Optional[str]:
    """中文城市名 → IATA 三字码（未知返回 None）。带「市/省」后缀也能匹配。"""
    c = (city or "").strip()
    if c in _IATA_MAP:
        return _IATA_MAP[c]
    # 去掉常见后缀再试（南昌市 -> 南昌）
    for suf in ("市", "地区", "特别行政区", "自治州"):
        if c.endswith(suf) and c[: -len(suf)] in _IATA_MAP:
            return _IATA_MAP[c[: -len(suf)]]
    return None


def _is_iata(s: str) -> bool:
    """判断是否为合法 IATA 三字码（三个 ASCII 英文字母）。
    注意：必须限定 ASCII，否则像「三清山」这种 3 个中文字也会被 isalpha() 误判为代码。"""
    s = (s or "").strip().upper()
    return len(s) == 3 and s.isascii() and s.isalpha()


def resolve_iata(value: str) -> str:
    """将城市名或三字码统一解析为 IATA 三字码；无法解析返回空串。"""
    if _is_iata(value):
        return value.strip().upper()
    return _city_to_iata(value) or ""


# ====================== Amadeus OAuth Token ======================
def amadeus_get_token() -> Optional[str]:
    """获取 Amadeus OAuth token，自动复用未过期的 token。"""
    if not (AMADEUS_API_KEY and AMADEUS_API_SECRET):
        return None

    state = get_state()
    now = time.time()
    if state.amadeus_token and now < state.amadeus_token_expire_ts - 30:
        return state.amadeus_token

    try:
        resp = requests.post(
            f"{AMADEUS_BASE_URL.rstrip('/')}/v1/security/oauth2/token",
            data={
                "grant_type": "client_credentials",
                "client_id": AMADEUS_API_KEY,
                "client_secret": AMADEUS_API_SECRET,
            },
            timeout=20,
        )
        resp.raise_for_status()
        j = resp.json()
        state.amadeus_token = j.get("access_token")
        state.amadeus_token_expire_ts = now + int(j.get("expires_in", 1800))
        logger.debug("Amadeus token 已刷新")
        return state.amadeus_token
    except Exception:
        logger.warning("Amadeus token 获取失败", exc_info=True)
        return None


__all__ = [
    "_IATA_MAP",
    "_city_to_iata",
    "_is_iata",
    "resolve_iata",
    "amadeus_get_token",
]

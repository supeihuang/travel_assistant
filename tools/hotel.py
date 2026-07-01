"""
酒店查询工具
— 高德 POI 酒店参考价
— Amadeus 实时酒店报价
"""
import logging
from typing import Optional

import requests

from travel_assistant.config import (
    AMADEUS_API_KEY,
    AMADEUS_API_SECRET,
    AMADEUS_BASE_URL,
    AMAP_WEB_KEY,
)
from travel_assistant.core.app_state import get_state
from travel_assistant.tools.registry import mcp
# 从共享工具导入，避免 hotel → transport 的循环依赖
from travel_assistant.tools.utils import _city_to_iata, _is_iata, amadeus_get_token

logger = logging.getLogger(__name__)


def _to_float(x):
    """安全转换为 float，支持 ¥/￥/元 前缀。"""
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip()
    if not s:
        return None
    for ch in ("¥", "￥", "元", "RMB"):
        s = s.replace(ch, "")
    try:
        return float(s.strip())
    except Exception:
        return None


# ====================== 高德酒店参考价 ======================
@mcp.tool(
    name="get_hotel_reference_prices_amap",
    description="酒店参考价粗算（高德 POI），返回 P25/P50/P75 价格",
)
def get_hotel_reference_prices_amap(
    city: str,
    keywords: str = "酒店",
    top_n: int = 15,
    min_rating: float = 0.0,
    max_cost: Optional[float] = None,
    city_limit: bool = True,
) -> str:
    if not AMAP_WEB_KEY:
        return "未配置高德 Web Key（AMAP_WEB_KEY）。"

    try:
        resp = requests.get(
            "https://restapi.amap.com/v5/place/text",
            params={
                "key": AMAP_WEB_KEY,
                "keywords": keywords,
                "region": city,
                "city_limit": "true" if city_limit else "false",
                "page_size": max(1, min(int(top_n), 25)),
                "page_num": 1,
                "show_fields": "business,photos",
            },
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"高德酒店搜索失败：{data.get('info')}"
        pois = data.get("pois") or []
        if not pois:
            return f"未找到：{city} - {keywords}"

        items = []
        costs = []
        for p in pois:
            biz = p.get("business") or {}
            rating = _to_float(biz.get("rating")) or 0.0
            cost = _to_float(biz.get("cost"))
            if rating < float(min_rating):
                continue
            if max_cost is not None and cost is not None and cost > float(max_cost):
                continue
            if cost is not None:
                costs.append(cost)
            items.append(
                {
                    "name": p.get("name"),
                    "address": (p.get("adname") or "") + (p.get("address") or ""),
                    "location": p.get("location") or "",
                    "rating": rating if rating else None,
                    "cost": cost,
                }
            )

        if not items:
            return f"未找到满足条件的结果：{city} - {keywords}"

        costs_sorted = sorted(costs)
        if costs_sorted:
            p25 = costs_sorted[max(0, int(len(costs_sorted) * 0.25) - 1)]
            p50 = costs_sorted[max(0, int(len(costs_sorted) * 0.50) - 1)]
            p75 = costs_sorted[max(0, int(len(costs_sorted) * 0.75) - 1)]
            summary = f"参考价（高德cost字段）：P25≈{p25:.0f}，中位≈{p50:.0f}，P75≈{p75:.0f} 元"
        else:
            summary = "参考价：本次结果大多没有返回 cost 字段"

        lines = [
            f"【酒店参考价（高德POI）】{city} - {keywords}",
            summary,
            f"展示前{min(len(items), int(top_n))}条：",
        ]
        for it in items[: int(top_n)]:
            cost_txt = (
                f"{it['cost']:.0f}元"
                if isinstance(it.get("cost"), (int, float))
                else "--"
            )
            rating_txt = (
                f"{it['rating']:.1f}"
                if isinstance(it.get("rating"), (int, float)) and it["rating"]
                else "--"
            )
            lines.append(
                f"- {it['name']}｜评分{rating_txt}｜参考价{cost_txt}｜{it['address']}｜{it['location']}"
            )
        return "\n".join(lines)
    except Exception as e:
        logger.warning("高德酒店查询异常", exc_info=True)
        return f"高德酒店参考价查询异常：{e}"


# ====================== Amadeus 酒店报价 ======================
@mcp.tool(
    name="get_hotel_offers_amadeus",
    description="酒店实时价格（Amadeus）",
)
def get_hotel_offers_amadeus(
    city: str,
    check_in: str,
    check_out: str,
    adults: int = 2,
    room_quantity: int = 1,
    top_n: int = 5,
) -> str:
    if not (AMADEUS_API_KEY and AMADEUS_API_SECRET):
        return "未配置 Amadeus 密钥，无法查询酒店价格。"

    tok = amadeus_get_token()
    if not tok:
        return "未配置 Amadeus 密钥，无法查询酒店价格。"

    city_code = _city_to_iata(city) or (city.strip().upper() if _is_iata(city) else "")
    if not city_code:
        return "无法识别城市的 IATA 城市码。"

    headers = {"Authorization": f"Bearer {tok}"}
    try:
        # 获取酒店列表
        resp_list = requests.get(
            f"{AMADEUS_BASE_URL.rstrip('/')}/v1/reference-data/locations/hotels/by-city",
            params={"cityCode": city_code},
            headers=headers,
            timeout=30,
        )
        resp_list.raise_for_status()
        hotels = resp_list.json().get("data") or []
        if not hotels:
            return f"未查到可预订酒店：{city}({city_code})"

        hotel_ids = [h.get("hotelId") for h in hotels[:20] if h.get("hotelId")]
        if not hotel_ids:
            return f"未获取到 hotelId：{city}({city_code})"

        # 查询报价
        resp = requests.get(
            f"{AMADEUS_BASE_URL.rstrip('/')}/v3/shopping/hotel-offers",
            params={
                "hotelIds": ",".join(hotel_ids),
                "adults": int(adults),
                "checkInDate": check_in,
                "checkOutDate": check_out,
                "roomQuantity": int(room_quantity),
            },
            headers=headers,
            timeout=40,
        )
        resp.raise_for_status()
        data = resp.json().get("data") or []
        if not data:
            return f"未查到酒店报价：{city} {check_in}~{check_out}"

        lines = [
            f"【酒店报价 - Amadeus】{city}({city_code}) {check_in}~{check_out}"
            f"（展示前{top_n}条）"
        ]
        shown = 0
        for item in data:
            hotel = item.get("hotel") or {}
            offers = item.get("offers") or []
            if not offers:
                continue
            # 只需最低价，用 min 即可（O(n)），无需全量排序 O(n log n)
            best = min(
                offers,
                key=lambda o: float(
                    ((o.get("price") or {}).get("total") or "1e18")
                ),
            )
            price = best.get("price") or {}
            lines.append(
                f"- {hotel.get('name') or hotel.get('hotelId')}："
                f"{price.get('total')}{price.get('currency')}"
            )
            shown += 1
            if shown >= int(top_n):
                break
        return "\n".join(lines)
    except Exception as e:
        logger.warning("Amadeus 酒店查询失败", exc_info=True)
        return f"查询酒店报价失败：{e}"
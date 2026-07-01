"""
RapidAPI 机票/酒店比价工具（替代已下线的 Amadeus 自助门户）
— 机票：sky-scrapper（Skyscanner 数据）searchAirport -> searchFlights
— 酒店：booking-com15（Booking.com 数据）searchDestination -> searchHotels

两个 API 都走「先解析地点 id，再查报价」的两步流程。
个人注册 RapidAPI 账号、订阅对应免费列表即可，仅需一个 RAPIDAPI_KEY。
注册与配置见《RapidAPI注册与配置指南.md》。

注：社区封装类 API 字段偶有变动，本模块解析全部用 .get() 容错；
若你订阅了不同列表，改 .env 里的 HOST，并按需微调下面的字段路径即可。
"""
import logging
from typing import Optional, Tuple

import requests

from travel_assistant.config import (
    RAPIDAPI_KEY,
    RAPIDAPI_FLIGHT_HOST,
    RAPIDAPI_HOTEL_HOST,
)
from travel_assistant.tools.registry import mcp
from travel_assistant.tools.utils import resolve_iata

logger = logging.getLogger(__name__)


def _require_key() -> Optional[str]:
    if not RAPIDAPI_KEY:
        return (
            "未配置 RapidAPI 密钥（RAPIDAPI_KEY）。"
            "请在 .env 中配置后重启，参见《RapidAPI注册与配置指南.md》。"
        )
    return None


def _rapidapi_get(host: str, path: str, params: dict, timeout: int = 30) -> dict:
    """统一的 RapidAPI GET 请求，自动带上 Key/Host 头。"""
    resp = requests.get(
        f"https://{host}{path}",
        params=params,
        headers={
            "X-RapidAPI-Key": RAPIDAPI_KEY,
            "X-RapidAPI-Host": host,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def _to_float(x, default=float("inf")) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ====================== 机票（sky-scrapper） ======================
def _resolve_sky_airport(query: str) -> Optional[Tuple[str, str]]:
    """searchAirport：城市名/三字码 -> (skyId, entityId)。取首个结果。"""
    data = _rapidapi_get(
        RAPIDAPI_FLIGHT_HOST,
        "/api/v1/flights/searchAirport",
        {"query": query, "locale": "en-US"},
    )
    items = data.get("data") or []
    if not items:
        return None
    top = items[0]
    sky_id = top.get("skyId") or (top.get("navigation") or {}).get("relevantFlightParams", {}).get("skyId")
    entity_id = top.get("entityId") or (top.get("navigation") or {}).get("relevantFlightParams", {}).get("entityId")
    if not sky_id or not entity_id:
        return None
    return str(sky_id), str(entity_id)


@mcp.tool(
    name="search_flights_rapidapi",
    description="查询机票（RapidAPI/sky-scrapper，Skyscanner 数据），按价格升序返回并标注最低价",
)
def search_flights_rapidapi(
    from_city: str,
    to_city: str,
    date: str,
    currency: str = "CNY",
    adults: int = 1,
    top_n: int = 6,
) -> str:
    """date 格式 YYYY-MM-DD。"""
    err = _require_key()
    if err:
        return err

    try:
        origin = _resolve_sky_airport(resolve_iata(from_city) or from_city)
        dest = _resolve_sky_airport(resolve_iata(to_city) or to_city)
        if not origin or not dest:
            return f"无法解析机场：{from_city}->{to_city}"

        data = _rapidapi_get(
            RAPIDAPI_FLIGHT_HOST,
            "/api/v2/flights/searchFlights",
            {
                "originSkyId": origin[0],
                "destinationSkyId": dest[0],
                "originEntityId": origin[1],
                "destinationEntityId": dest[1],
                "date": date,
                "cabinClass": "economy",
                "adults": int(adults),
                "currency": (currency or "CNY").upper(),
                "sortBy": "price_high",
            },
        )
        itineraries = ((data.get("data") or {}).get("itineraries")) or []
        if not itineraries:
            return f"未查到 {from_city}->{to_city} {date} 的机票"

        itineraries.sort(key=lambda it: _to_float((it.get("price") or {}).get("raw")))

        lines = [
            f"【机票 - RapidAPI/Skyscanner】{from_city}->{to_city} {date}"
            f"（按价格升序，前{min(len(itineraries), int(top_n))}条）"
        ]
        for i, it in enumerate(itineraries[: int(top_n)], 1):
            price = (it.get("price") or {}).get("formatted") or (it.get("price") or {}).get("raw")
            legs = it.get("legs") or []
            leg0 = legs[0] if legs else {}
            dep = leg0.get("departure") or ""
            arr = leg0.get("arrival") or ""
            stops = leg0.get("stopCount")
            stop_txt = "直飞" if stops in (0, "0") else f"经停{stops}"
            carriers = (leg0.get("carriers") or {}).get("marketing") or []
            airline = "/".join(c.get("name", "") for c in carriers if c.get("name")) or "--"
            tag = " 💰最便宜" if i == 1 else ""
            lines.append(f"{i}. {airline}｜{dep}→{arr}｜{stop_txt}｜{price}{tag}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("RapidAPI 机票查询异常", exc_info=True)
        return f"机票查询异常：{e}"


# ====================== 酒店（booking-com15） ======================
def _resolve_booking_dest(query: str) -> Optional[Tuple[str, str]]:
    """searchDestination：城市名 -> (dest_id, search_type)。取首个结果。"""
    data = _rapidapi_get(
        RAPIDAPI_HOTEL_HOST,
        "/api/v1/hotels/searchDestination",
        {"query": query},
    )
    items = data.get("data") or []
    if not items:
        return None
    top = items[0]
    dest_id = top.get("dest_id")
    search_type = top.get("search_type") or top.get("dest_type") or "CITY"
    if not dest_id:
        return None
    return str(dest_id), str(search_type)


@mcp.tool(
    name="search_hotels_rapidapi",
    description="查询酒店（RapidAPI/booking-com15，Booking.com 数据），按总价升序返回并标注最低价",
)
def search_hotels_rapidapi(
    city: str,
    check_in: str,
    check_out: str,
    currency: str = "CNY",
    adults: int = 2,
    room_qty: int = 1,
    top_n: int = 6,
) -> str:
    """check_in / check_out 格式 YYYY-MM-DD。"""
    err = _require_key()
    if err:
        return err

    try:
        dest = _resolve_booking_dest(city)
        if not dest:
            return f"无法解析城市：{city}"

        data = _rapidapi_get(
            RAPIDAPI_HOTEL_HOST,
            "/api/v1/hotels/searchHotels",
            {
                "dest_id": dest[0],
                "search_type": dest[1],
                "arrival_date": check_in,
                "departure_date": check_out,
                "adults": int(adults),
                "room_qty": int(room_qty),
                "currency_code": (currency or "CNY").upper(),
                "languagecode": "zh-cn",
            },
            timeout=40,
        )
        hotels = ((data.get("data") or {}).get("hotels")) or []
        if not hotels:
            return f"未查到 {city} {check_in}~{check_out} 的酒店"

        def _price(h):
            return _to_float(
                (((h.get("property") or {}).get("priceBreakdown") or {}).get("grossPrice") or {}).get("value")
                or ((h.get("priceBreakdown") or {}).get("grossPrice") or {}).get("value")
            )

        hotels.sort(key=_price)

        lines = [
            f"【酒店 - RapidAPI/Booking.com】{city} {check_in}~{check_out}"
            f"（按总价升序，前{min(len(hotels), int(top_n))}条）"
        ]
        for i, h in enumerate(hotels[: int(top_n)], 1):
            prop = h.get("property") or {}
            name = prop.get("name") or h.get("hotel_name") or "未知酒店"
            gross = (
                ((prop.get("priceBreakdown") or {}).get("grossPrice") or {})
                or ((h.get("priceBreakdown") or {}).get("grossPrice") or {})
            )
            val = gross.get("value")
            cur = gross.get("currency") or (currency or "CNY").upper()
            score = prop.get("reviewScore") or "--"
            price_txt = f"{val:.0f}{cur}" if isinstance(val, (int, float)) else "--"
            tag = " 💰最便宜" if i == 1 else ""
            lines.append(f"{i}. {name}｜评分{score}｜总价{price_txt}{tag}")
        lines.append("（价格为整段入住总价，下单前以 Booking 实时价为准）")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("RapidAPI 酒店查询异常", exc_info=True)
        return f"酒店查询异常：{e}"

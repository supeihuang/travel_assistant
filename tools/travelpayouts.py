"""
Travelpayouts 聚合比价工具
— 机票：Aviasales Data API（v3/prices_for_dates），已聚合多家 OTA 报价
— 酒店：Hotellook cache API（v2/cache.json），聚合 Booking/Agoda/携程等最低价

特点：单次查询返回多条候选，按价格升序排序并标注「💰最便宜」，
供「一次查询找最便宜机票/酒店」场景使用。

注册与配置：见项目根目录《Travelpayouts注册与配置指南.md》。
只需在 .env 配置 TRAVELPAYOUTS_TOKEN（个人免费）即可启用。
"""
import logging
from typing import Optional

import requests

from travel_assistant.config import TRAVELPAYOUTS_TOKEN, TRAVELPAYOUTS_MARKER
from travel_assistant.tools.registry import mcp
from travel_assistant.tools.utils import resolve_iata

logger = logging.getLogger(__name__)

_FLIGHT_API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
_HOTEL_API = "https://engine.hotellook.com/api/v2/cache.json"


def _require_token() -> Optional[str]:
    if not TRAVELPAYOUTS_TOKEN:
        return (
            "未配置 Travelpayouts 令牌（TRAVELPAYOUTS_TOKEN）。"
            "请在 .env 中配置后重启，参见《Travelpayouts注册与配置指南.md》。"
        )
    return None


def _to_float(x, default=float("inf")) -> float:
    """安全转 float，失败返回 default（用于排序时把无价的排到最后）。"""
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ====================== 机票比价（最便宜） ======================
@mcp.tool(
    name="search_cheapest_flight",
    description=(
        "查询某航线最便宜机票（Travelpayouts/Aviasales 聚合多家 OTA 报价），"
        "按价格升序返回多条候选并标注最低价"
    ),
)
def search_cheapest_flight(
    from_city: str,
    to_city: str,
    date: str,
    return_date: Optional[str] = None,
    currency: str = "cny",
    top_n: int = 8,
) -> str:
    """date 支持 YYYY-MM-DD（指定日）或 YYYY-MM（整月找最低）。"""
    err = _require_token()
    if err:
        return err

    o = resolve_iata(from_city)
    d = resolve_iata(to_city)
    if not o or not d:
        return f"无法识别出发/到达城市的 IATA 三字码：{from_city}->{to_city}"

    params = {
        "origin": o,
        "destination": d,
        "departure_at": date,
        "currency": currency,
        "sorting": "price",
        "limit": max(1, min(int(top_n), 30)),
        "one_way": "false" if return_date else "true",
        "token": TRAVELPAYOUTS_TOKEN,
    }
    if return_date:
        params["return_at"] = return_date
    if TRAVELPAYOUTS_MARKER:
        params["marker"] = TRAVELPAYOUTS_MARKER

    try:
        resp = requests.get(_FLIGHT_API, params=params, timeout=25)
        resp.raise_for_status()
        payload = resp.json()
        if not payload.get("success", True):
            return f"机票比价失败：{payload.get('error') or '接口返回失败'}"
        data = payload.get("data") or []
        if not data:
            return f"未查到 {from_city}({o})→{to_city}({d}) {date} 的机票报价"

        cur = (payload.get("currency") or currency).upper()
        data.sort(key=lambda x: _to_float(x.get("price")))

        lines = [
            f"【机票比价 - Travelpayouts】{from_city}({o})→{to_city}({d}) {date}"
            f"（按价格升序，前{min(len(data), int(top_n))}条）"
        ]
        for i, f in enumerate(data[: int(top_n)], 1):
            price = f.get("price")
            airline = f.get("airline") or ""
            flight_no = f.get("flight_number") or ""
            dep = f.get("departure_at") or ""
            transfers = f.get("transfers")
            tag = " 💰最便宜" if i == 1 else ""
            stop_txt = (
                "直飞" if transfers in (0, "0") else f"经停{transfers}"
            )
            lines.append(
                f"{i}. {airline}{flight_no}｜出发{dep}｜{stop_txt}｜{price}{cur}{tag}"
            )
        lines.append("（数据来自 Travelpayouts 聚合缓存，下单前以 OTA 实时价为准）")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("Travelpayouts 机票比价异常", exc_info=True)
        return f"机票比价异常：{e}"


# ====================== 酒店比价（最便宜） ======================
@mcp.tool(
    name="search_cheapest_hotel",
    description=(
        "查询某城市最便宜酒店（Travelpayouts/Hotellook 聚合 Booking/Agoda/携程等报价），"
        "按起价升序返回多条候选并标注最低价"
    ),
)
def search_cheapest_hotel(
    city: str,
    check_in: str,
    check_out: str,
    currency: str = "cny",
    top_n: int = 8,
) -> str:
    """check_in / check_out 格式 YYYY-MM-DD。city 支持中文或英文城市名。"""
    err = _require_token()
    if err:
        return err

    params = {
        "location": city,
        "checkIn": check_in,
        "checkOut": check_out,
        "currency": currency,
        "limit": max(1, min(int(top_n), 30)),
        "token": TRAVELPAYOUTS_TOKEN,
    }
    if TRAVELPAYOUTS_MARKER:
        params["marker"] = TRAVELPAYOUTS_MARKER

    try:
        resp = requests.get(_HOTEL_API, params=params, timeout=25)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict):
            # 出错时 Hotellook 返回 {"status":"...","error":...}
            if data.get("error") or data.get("status") == "error":
                return f"酒店比价失败：{data.get('error') or data}"
            data = data.get("hotels") or []
        if not data:
            return f"未查到 {city} {check_in}~{check_out} 的酒店报价"

        cur = currency.upper()
        # priceFrom 为该酒店最低起价，按它升序
        data.sort(key=lambda h: _to_float(h.get("priceFrom")))

        lines = [
            f"【酒店比价 - Travelpayouts】{city} {check_in}~{check_out}"
            f"（按起价升序，前{min(len(data), int(top_n))}条）"
        ]
        for i, h in enumerate(data[: int(top_n)], 1):
            name = h.get("hotelName") or h.get("hotelId") or "未知酒店"
            price_from = h.get("priceFrom")
            stars = h.get("stars")
            star_txt = f"{stars}星" if stars else "--"
            tag = " 💰最便宜" if i == 1 else ""
            price_txt = (
                f"{price_from:.0f}{cur}"
                if isinstance(price_from, (int, float))
                else "--"
            )
            lines.append(f"{i}. {name}｜{star_txt}｜起价{price_txt}{tag}")
        lines.append("（数据来自 Hotellook 聚合缓存，下单前以 OTA 实时价为准）")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("Travelpayouts 酒店比价异常", exc_info=True)
        return f"酒店比价异常：{e}"

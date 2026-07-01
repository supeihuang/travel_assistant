"""
高德公交/地铁路径规划工具
— 给两个地点名 + 城市，返回真实的公交/地铁换乘方案（几号线、上下车站、票价、时长），
  让行程里的市内交通从「大模型推断」变成「实查」。

接口：v3/direction/transit/integrated（同城公交地铁换乘）
"""
import logging
from typing import Optional

import requests

from travel_assistant.config import AMAP_WEB_KEY
from travel_assistant.tools.cache import cache_get, cache_set, make_key
from travel_assistant.tools.registry import mcp

logger = logging.getLogger(__name__)


def _geocode(place: str, city: str) -> Optional[str]:
    """地点名 → 'lng,lat'（取该城市下最匹配的一个 POI）。带缓存。"""
    ckey = make_key("geocode", [place, city])
    hit = cache_get(ckey)
    if hit is not None:
        return hit or None
    try:
        resp = requests.get(
            "https://restapi.amap.com/v5/place/text",
            params={"key": AMAP_WEB_KEY, "keywords": place, "region": city,
                    "city_limit": "true", "page_size": 1},
            timeout=12,
        )
        resp.raise_for_status()
        pois = resp.json().get("pois") or []
        loc = pois[0].get("location") if pois else ""
        cache_set(ckey, loc or "", ttl=1800)
        return loc or None
    except Exception:
        logger.debug("地点地理编码失败：%s@%s", place, city, exc_info=True)
        return None


@mcp.tool(
    name="transit_route",
    description="查询市内公交/地铁换乘方案（几号线、上下车站、票价、时长），用于行程内交通",
)
def transit_route(from_place: str, to_place: str, city: str) -> str:
    """from_place/to_place 为地点名（如 故宫、王府井），city 为所在城市。"""
    if not AMAP_WEB_KEY:
        return "未配置高德 Web Key（AMAP_WEB_KEY），无法查询公交路线。"
    city = (city or "").strip()
    o = _geocode(from_place, city)
    d = _geocode(to_place, city)
    if not o or not d:
        return f"无法定位地点：{from_place if not o else to_place}（{city}）"

    ckey = make_key("transit", [o, d, city])
    cached = cache_get(ckey)
    if cached is not None:
        return cached

    try:
        resp = requests.get(
            "https://restapi.amap.com/v3/direction/transit/integrated",
            params={"key": AMAP_WEB_KEY, "origin": o, "destination": d,
                    "city": city, "strategy": 0, "extensions": "base"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"公交查询失败：{data.get('info')}"
        transits = ((data.get("route") or {}).get("transits")) or []
        if not transits:
            return f"未找到 {from_place}→{to_place} 的公交/地铁方案（可能距离很近，可步行/打车）"

        t = transits[0]
        fare = t.get("cost") or ((data.get("route") or {}).get("taxi_cost") and "") or ""
        duration_min = int(float(t.get("duration", 0))) // 60
        walk_m = int(float(t.get("walking_distance", 0)))

        steps = []
        for seg in t.get("segments") or []:
            bus = seg.get("bus") or {}
            for bl in bus.get("buslines") or []:
                name = bl.get("name") or ""
                dep = (bl.get("departure_stop") or {}).get("name") or ""
                arr = (bl.get("arrival_stop") or {}).get("name") or ""
                if name:
                    steps.append(f"{name}（{dep}上→{arr}下）")
        route_txt = " → ".join(steps) if steps else "可步行/打车直达"

        fare_txt = f"，票价约¥{fare}" if fare else ""
        result = (
            f"【公交/地铁】{from_place} → {to_place}（{city}）\n"
            f"{route_txt}\n约 {duration_min} 分钟，步行约 {walk_m} 米{fare_txt}"
        )
        cache_set(ckey, result, ttl=1800)
        return result
    except Exception as e:
        logger.warning("公交路径规划异常", exc_info=True)
        return f"公交路径规划异常：{e}"

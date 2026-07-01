"""
高德地图工具
— POI 搜索、周边搜索、地理编码、驾车路线
— 统一 key 校验 + 结构化日志
"""
import logging
from typing import Optional

import requests

from travel_assistant.config import AMAP_WEB_KEY
from travel_assistant.tools.registry import mcp

logger = logging.getLogger(__name__)


def _require_amap_key() -> Optional[str]:
    if not AMAP_WEB_KEY:
        return "未配置高德 Web Key（AMAP_WEB_KEY），请在环境变量中设置。"
    return None


@mcp.tool(
    name="amap_poi_search",
    description="高德 POI 关键字搜索（景点/餐厅/酒店等）",
)
def amap_poi_search(
    keywords: str,
    city: str,
    types: Optional[str] = None,
    page_size: int = 10,
    page_num: int = 1,
    city_limit: bool = True,
) -> str:
    err = _require_amap_key()
    if err:
        return err

    params = {
        "key": AMAP_WEB_KEY,
        "keywords": keywords,
        "region": city,
        "city_limit": "true" if city_limit else "false",
        "page_size": max(1, min(int(page_size), 25)),
        "page_num": max(1, int(page_num)),
        "show_fields": "business,photos",
    }
    if types:
        params["types"] = types

    try:
        resp = requests.get(
            "https://restapi.amap.com/v5/place/text", params=params, timeout=20
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"高德POI搜索失败：{data.get('info')}"
        pois = data.get("pois") or []
        if not pois:
            return f"未找到：{city} - {keywords}"

        lines = [f"【高德POI搜索】{city} - {keywords}（展示前{min(len(pois), page_size)}条）"]
        for i, p in enumerate(pois[: int(page_size)], 1):
            name = p.get("name")
            addr = p.get("address") or ""
            adname = p.get("adname") or ""
            loc = p.get("location") or ""
            biz = p.get("business") or {}
            extra = []
            if biz.get("rating"):
                extra.append(f"评分{biz['rating']}")
            if biz.get("cost"):
                extra.append(f"人均/参考价{biz['cost']}")
            if biz.get("tag"):
                extra.append(f"标签{biz['tag']}")
            opentime = (
                biz.get("opentime_today")
                or biz.get("opentime_week")
                or ""
            )
            if opentime:
                extra.append(f"时间{opentime}")
            extra_text = ("；" + "，".join(extra)) if extra else ""
            lines.append(f"{i}. {name}｜{adname}{addr}｜{loc}{extra_text}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("高德POI搜索异常", exc_info=True)
        return f"高德POI搜索异常：{e}"


@mcp.tool(
    name="amap_poi_around",
    description="高德 POI 周边搜索",
)
def amap_poi_around(
    location: str,
    keywords: str,
    radius: int = 3000,
    types: Optional[str] = None,
    page_size: int = 10,
    page_num: int = 1,
) -> str:
    err = _require_amap_key()
    if err:
        return err

    params = {
        "key": AMAP_WEB_KEY,
        "location": location,
        "keywords": keywords,
        "radius": max(0, min(int(radius), 50000)),
        "sortrule": "distance",
        "page_size": max(1, min(int(page_size), 25)),
        "page_num": max(1, int(page_num)),
        "show_fields": "business,photos",
    }
    if types:
        params["types"] = types

    try:
        resp = requests.get(
            "https://restapi.amap.com/v5/place/around", params=params, timeout=20
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"高德周边搜索失败：{data.get('info')}"
        pois = data.get("pois") or []
        if not pois:
            return f"附近未找到：{keywords}"

        lines = [
            f"【高德周边】{keywords}｜中心点{location}｜半径{radius}m"
            f"（展示前{min(len(pois), page_size)}条）"
        ]
        for i, p in enumerate(pois[: int(page_size)], 1):
            name = p.get("name")
            dist = p.get("distance") or ""
            addr = p.get("address") or ""
            loc = p.get("location") or ""
            biz = p.get("business") or {}
            extra = []
            if biz.get("rating"):
                extra.append(f"评分{biz['rating']}")
            if biz.get("cost"):
                extra.append(f"参考价{biz['cost']}")
            extra_text = ("；" + "，".join(extra)) if extra else ""
            lines.append(f"{i}. {name}｜{dist}m｜{addr}｜{loc}{extra_text}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("高德周边搜索异常", exc_info=True)
        return f"高德周边搜索异常：{e}"


@mcp.tool(
    name="amap_geocode",
    description="高德 地理编码：地址 -> 坐标",
)
def amap_geocode(address: str, city: Optional[str] = None) -> str:
    err = _require_amap_key()
    if err:
        return err

    params = {"key": AMAP_WEB_KEY, "address": address}
    if city:
        params["city"] = city

    try:
        resp = requests.get(
            "https://restapi.amap.com/v3/geocode/geo", params=params, timeout=20
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"地理编码失败：{data.get('info')}"
        geos = data.get("geocodes") or []
        if not geos:
            return f"未找到地址：{address}"
        g0 = geos[0]
        return f"{g0.get('location')}（匹配：{g0.get('formatted_address', address)}）"
    except Exception as e:
        logger.warning("地理编码异常", exc_info=True)
        return f"地理编码异常：{e}"


@mcp.tool(
    name="amap_route_driving",
    description="高德 驾车路径规划",
)
def amap_route_driving(origin: str, destination: str, strategy: int = 0) -> str:
    err = _require_amap_key()
    if err:
        return err

    try:
        resp = requests.get(
            "https://restapi.amap.com/v3/direction/driving",
            params={
                "key": AMAP_WEB_KEY,
                "origin": origin,
                "destination": destination,
                "strategy": int(strategy),
                "extensions": "base",
            },
            timeout=25,
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return f"驾车路径规划失败：{data.get('info')}"
        paths = (data.get("route") or {}).get("paths") or []
        if not paths:
            return "未返回可用路线"
        p0 = paths[0]
        distance_m = int(float(p0.get("distance", 0)))
        duration_s = int(float(p0.get("duration", 0)))
        toll = p0.get("tolls")
        return (
            f"【驾车路线】{origin} -> {destination}\n"
            f"- 距离：{distance_m / 1000:.1f} km\n"
            f"- 用时：{duration_s / 60:.0f} 分钟\n"
            f"- 预计过路费：{toll if toll is not None else '--'} 元"
        )
    except Exception as e:
        logger.warning("驾车路径规划异常", exc_info=True)
        return f"驾车路径规划异常：{e}"
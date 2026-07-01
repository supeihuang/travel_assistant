"""
预算 & 旅行规划工具
— 预算粗估
— 一键旅行规划（并行多 API 聚合）
优化：根据 themes 参数动态裁剪 API 调用
"""
import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import List, Optional

import requests

from travel_assistant.config import AMAP_WEB_KEY
from travel_assistant.tools.cache import cache_get, cache_set, make_key
from travel_assistant.tools.registry import mcp
from travel_assistant.tools.weather import get_weather_forecast_precise
from travel_assistant.tools.amap import amap_poi_search
from travel_assistant.tools.hotel import get_hotel_reference_prices_amap
from travel_assistant.tools.transport import (
    get_train_tickets_12306,
    compare_train_flight,
)
from travel_assistant.tools.web_guide import search_travel_guide

logger = logging.getLogger(__name__)


@mcp.tool(
    name="estimate_trip_budget",
    description="旅游预算粗估（人民币）",
)
def estimate_trip_budget(
    days: int,
    people: int = 1,
    transport: str = "train",
    hotel_level: str = "mid",
    city_count: int = 1,
    hotel_per_night_real: Optional[float] = None,
    intercity_per_person_real: Optional[float] = None,
    from_origin: bool = True,
) -> str:
    """
    旅游预算粗估。
    hotel_per_night_real / intercity_per_person_real：若提供（来自真实查询的酒店/机票价），
    则用真实价回填，替代固定经验单价，使估算更贴近实际。
    from_origin：是否从外地出发（需往返）。True 时城际交通含**往返出发地的 2 段**；
                 纯本地玩（人已在目的地）传 False。
    """
    days = max(1, int(days))
    people = max(1, int(people))
    city_count = max(1, int(city_count))
    table_hotel = {"economy": 260, "mid": 650, "comfort": 1200}.get(hotel_level, 650)
    # 优先用真实酒店均价
    hotel_per_night = float(hotel_per_night_real) if hotel_per_night_real else table_hotel
    hotel_src = "真实查价" if hotel_per_night_real else "经验单价"
    rooms = (people + 1) // 2
    hotel_total = int(hotel_per_night * max(1, days - 1) * rooms)
    living_total = (160 + 80 + 120) * days * people
    # 单程段数：往返出发地算 2 段 + 行程内城市间移动 (city_count-1) 段
    legs = (2 if from_origin else 0) + max(0, city_count - 1)
    inter_src = "经验单价"
    if transport == "self_drive":
        # 自驾按天计油费/过路，不按段
        intercity = 450 * days + 60 * days * people
    elif intercity_per_person_real:
        # 真实城际单价（如最低单程机票/高铁价），按段数与人数计
        intercity = int(float(intercity_per_person_real) * legs * people)
        inter_src = "真实查价"
    elif transport == "flight":
        intercity = 1200 * legs * people
    else:
        intercity = 550 * legs * people
    base = hotel_total + living_total + intercity
    return (
        f"【预算粗估（人民币）】\n- 人数：{people}，天数：{days}，城市数：{city_count}\n"
        f"- 交通：{transport}，酒店档位：{hotel_level}\n"
        f"- 估算区间：{int(base * 0.8)}～{int(base * 1.3)} 元\n"
        f"（含：住宿≈{hotel_total}[{hotel_src}]，吃行玩≈{living_total}，"
        f"城际交通≈{intercity}[{inter_src}]）"
    )


@mcp.tool(
    name="search_scenic_spots",
    description="搜索城市热门景点/景区，返回名称、地址、评分、类型",
)
def search_scenic_spots(city: str, top_n: int = 10) -> str:
    """搜索城市景区/景点。"""
    return amap_poi_search(
        keywords="景点", city=city, types="110000|140000", page_size=top_n
    )


# ====================== 结构化 POI（含坐标，供按天编排） ======================
def _amap_pois(params: dict) -> List[dict]:
    """调高德 v5/place/text，返回结构化 POI 列表（含坐标）。失败返回空列表。带 30 分钟缓存。"""
    if not AMAP_WEB_KEY:
        return []
    ckey = make_key("amap_pois", params)
    cached = cache_get(ckey)
    if cached is not None:
        return cached
    try:
        params = {**params, "key": AMAP_WEB_KEY, "show_fields": "business,photos"}
        resp = requests.get(
            "https://restapi.amap.com/v5/place/text", params=params, timeout=20
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("status")) != "1":
            return []
        out = []
        for p in data.get("pois") or []:
            loc = (p.get("location") or "").split(",")
            if len(loc) != 2:
                continue
            try:
                lng, lat = float(loc[0]), float(loc[1])
            except ValueError:
                continue
            biz = p.get("business") or {}
            photos = p.get("photos") or []
            photo_url = ""
            if photos and isinstance(photos[0], dict):
                photo_url = photos[0].get("url") or ""
            out.append({
                "name": p.get("name"),
                "lng": lng, "lat": lat,
                "address": (p.get("adname") or "") + (p.get("address") or ""),
                "rating": biz.get("rating"),
                "photo": photo_url,
            })
        cache_set(ckey, out, ttl=1800)  # 30 分钟
        return out
    except Exception:
        logger.warning("高德结构化POI查询失败", exc_info=True)
        return []


def _cluster_by_geo(spots: List[dict], days: int):
    """按地理位置把景点就近分成 days 组：沿离散度更大的主轴排序后均分。
    返回 (groups, axis_label)。"""
    n = len(spots)
    days = max(1, days)
    if n <= days:
        return [[s] for s in spots], "经度"
    lngs = [s["lng"] for s in spots]
    lats = [s["lat"] for s in spots]

    def _var(xs):
        m = sum(xs) / len(xs)
        return sum((x - m) ** 2 for x in xs) / len(xs)

    # 经纬度量纲接近，直接比方差选主轴；经度方向≈东西，纬度方向≈南北
    use_lng = _var(lngs) >= _var(lats)
    key = "lng" if use_lng else "lat"
    order = sorted(spots, key=lambda s: s[key])
    groups: List[List[dict]] = [[] for _ in range(days)]
    base, rem = divmod(n, days)
    idx = 0
    for d in range(days):
        size = base + (1 if d < rem else 0)
        groups[d] = order[idx: idx + size]
        idx += size
    return groups, ("由西向东" if use_lng else "由南向北")


@mcp.tool(
    name="plan_daily_itinerary",
    description="按天行程表：把城市景点按地理位置就近分到每一天，并为每天推荐附近美食",
)
def plan_daily_itinerary(
    city: str,
    days: int = 3,
    spots_per_day: int = 3,
    with_food: bool = True,
    must_have: str = "",
) -> str:
    """把景点按地理位置编排成 day-by-day 行程，避免每天来回奔波。
    must_have：用户勾选的必去景点（逗号/顿号分隔），会强制纳入行程并标★必去。"""
    days = max(1, int(days))
    spots_per_day = max(1, int(spots_per_day))
    if not AMAP_WEB_KEY:
        return "未配置高德 Web Key（AMAP_WEB_KEY），无法生成按天行程。"

    # 必去景点：逐个取坐标，强制纳入（标记 must=True）
    must_names = [x.strip() for x in re.split(r"[,，、;；]", must_have or "") if x.strip()]
    must_spots: List[dict] = []
    missing_must: List[str] = []
    if must_names:
        def _fetch_named(name):
            res = _amap_pois({
                "keywords": name, "region": city, "city_limit": "true",
                "page_size": 1, "page_num": 1,
            })
            if res:
                res[0]["must"] = True
                return name, res[0]
            return name, None
        with ThreadPoolExecutor(max_workers=min(len(must_names), 5)) as p:
            for nm, poi in p.map(_fetch_named, must_names):
                if poi:
                    must_spots.append(poi)
                else:
                    missing_must.append(nm)

    want = days * spots_per_day + days  # 多取一些用于分组
    # 拉一个较大的候选池，再按知名度筛选
    spots = _amap_pois({
        "keywords": "景点", "region": city, "city_limit": "true",
        "types": "110000|140000", "page_size": 25, "page_num": 1,
    })
    if not spots and not must_spots:
        return f"未获取到 {city} 的景点数据（可能城市名有误或高德额度限制）。"

    # 知名度优先：按高德评分降序，取出最知名的一批，再做地理分组
    def _rate(s) -> float:
        try:
            return float(s.get("rating"))
        except (TypeError, ValueError):
            return 0.0

    spots.sort(key=_rate, reverse=True)
    # 必去景点全部保留在前，通用景点去重后补足到 want
    must_set = {s.get("name") for s in must_spots}
    general = [s for s in spots if s.get("name") not in must_set]
    pool = must_spots + general[: max(0, want - len(must_spots))]
    groups, direction = _cluster_by_geo(pool, days)

    # 为每天的地理中心并行查附近美食
    food_by_day = {}
    if with_food:
        def _day_food(i_group):
            i, grp = i_group
            if not grp:
                return i, []
            clng = sum(s["lng"] for s in grp) / len(grp)
            clat = sum(s["lat"] for s in grp) / len(grp)
            return i, _amap_pois({
                "keywords": "美食", "location": f"{clng:.6f},{clat:.6f}",
                "radius": 3000, "page_size": 3, "page_num": 1,
            })
        with ThreadPoolExecutor(max_workers=min(days, 5)) as pool:
            for i, food in pool.map(_day_food, list(enumerate(groups))):
                food_by_day[i] = food

    lines = [f"【{city} {days}日行程表】（景点按地理位置就近分组，{direction}推进）\n"]
    for i, grp in enumerate(groups):
        lines.append(f"## 📅 第 {i + 1} 天")
        if not grp:
            lines.append("- （景点不足，可自由安排或机动调整）")
        # 必去景点优先展示，且永不被挤到备选
        must = [s for s in grp if s.get("must")]
        others = [s for s in grp if not s.get("must")]
        primary = must + others[: max(0, spots_per_day - len(must))]
        backup = others[max(0, spots_per_day - len(must)):]
        for s in primary:
            rating = f"⭐{s['rating']}" if s.get("rating") else ""
            star = "★必去 " if s.get("must") else ""
            lines.append(f"- 🏯 {star}{s['name']} {rating}｜{s['address']}")
            if s.get("photo"):
                lines.append(f"  ![{s['name']}]({s['photo']})")
        for s in backup:
            lines.append(f"  · 备选：{s['name']}")
        foods = food_by_day.get(i) or []
        if foods:
            food_txt = "、".join(f"{f['name']}" for f in foods[:3])
            lines.append(f"- 🍜 附近美食：{food_txt}")
        lines.append("")
    if missing_must:
        lines.append(f"⚠️ 以下必去景点在 {city} 未匹配到，已跳过：{('、'.join(missing_must))}（可换更标准的名称重试）")
    lines.append("（行程为就近分组的建议草案，具体可按开放时间/个人兴趣调整顺序）")
    return "\n".join(lines)


def recommend_spot_choices(city: str, top_n: int = 20):
    """给 UI 用：返回某地（市或省）知名度最高的景点 [(显示标签, 景点名), ...]，供勾选必去。
    多关键词合并 + city_limit=false：目的地填省份(如 江西)时尽量覆盖全省名景(庐山/5A/4A 景区等)，
    不局限省会。注：高德检索偏向省会，无法穷尽全省，冷门名景可直接把名称填进目的地。"""
    city = (city or "").strip()
    if not city or not AMAP_WEB_KEY:
        return []
    # 合并多组查询：通用景点 + 5A/4A 景区，扩大省域覆盖
    queries = [
        {"keywords": "景点", "types": "110000|140000"},
        {"keywords": "5A景区", "types": "110200"},
        {"keywords": "4A景区", "types": "110200"},
    ]
    spots = []
    for q in queries:
        spots += _amap_pois({
            **q, "region": city, "city_limit": "false",
            "page_size": 25, "page_num": 1,
        })

    def _rate(s) -> float:
        try:
            return float(s.get("rating"))
        except (TypeError, ValueError):
            return 0.0

    # 按星级（评分）排序：评分为主，同分时真景区(含风景/景区/名胜/山/湖等)略优先
    scenic_kw = ("风景", "景区", "名胜", "国家级", "古镇", "古村", "古城", "山", "湖", "峡", "瀑", "5A", "4A")
    park_kw = ("公园", "广场", "市民", "湿地", "动物园", "乐园")

    def _score(s):
        name = s.get("name") or ""
        is_scenic = any(k in name for k in scenic_kw) and not any(k in name for k in park_kw)
        return (_rate(s), 1 if is_scenic else 0)  # 评分为第一排序键

    spots.sort(key=_score, reverse=True)
    out, seen = [], set()
    for s in spots:
        name = s.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        r = s.get("rating")
        out.append((f"{name}" + (f"  ⭐{r}" if r else ""), name))
        if len(out) >= top_n:
            break
    return out


def recommend_spot_photos(city: str, top_n: int = 8):
    """返回某地高分景点的 [(名称, 图片URL), ...]（仅含有图的），用于给规划确定性配图。"""
    city = (city or "").strip()
    if not city or not AMAP_WEB_KEY:
        return []
    spots = _amap_pois({
        "keywords": "景点", "region": city, "city_limit": "false",
        "types": "110000|140000", "page_size": 25, "page_num": 1,
    })

    def _rate(s) -> float:
        try:
            return float(s.get("rating"))
        except (TypeError, ValueError):
            return 0.0

    spots.sort(key=_rate, reverse=True)
    out, seen = [], set()
    for s in spots:
        name, photo = s.get("name"), s.get("photo")
        if name and photo and name not in seen:
            seen.add(name)
            out.append((name, photo))
        if len(out) >= top_n:
            break
    return out


def recommend_food_choices(city: str, top_n: int = 15):
    """给 UI 用：返回某地（市或省）评分最高的美食/餐厅 [(显示标签, 店名), ...]，供勾选想吃。"""
    city = (city or "").strip()
    if not city or not AMAP_WEB_KEY:
        return []
    pois = _amap_pois({
        "keywords": "美食", "region": city, "city_limit": "false",
        "types": "050000", "page_size": 25, "page_num": 1,
    })

    def _rate(s) -> float:
        try:
            return float(s.get("rating"))
        except (TypeError, ValueError):
            return 0.0

    pois.sort(key=_rate, reverse=True)
    out, seen = [], set()
    for s in pois:
        name = s.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        r = s.get("rating")
        out.append((f"{name}" + (f"  ⭐{r}" if r else ""), name))
        if len(out) >= top_n:
            break
    return out


# ====================== 从查询结果里抽取真实价格，用于预算回填 ======================
def _extract_min_cny(text: str) -> Optional[float]:
    """从交通结果文本里提取最低的人民币价格（如机票￥690）。无则 None。"""
    if not text:
        return None
    nums = re.findall(r"[￥¥]\s*(\d+(?:\.\d+)?)", text)
    nums += re.findall(r"(\d+(?:\.\d+)?)\s*(?:元|CNY)", text)
    vals = [float(n) for n in nums if float(n) > 0]
    return min(vals) if vals else None


def _extract_hotel_per_night(text: str) -> Optional[float]:
    """从高德酒店参考价文本里提取每晚中位价（中位≈x）。无则 None。"""
    if not text:
        return None
    m = re.search(r"中位≈\s*(\d+(?:\.\d+)?)", text)
    if m:
        return float(m.group(1))
    nums = sorted(float(n) for n in re.findall(r"(\d+(?:\.\d+)?)\s*元", text))
    return nums[len(nums) // 2] if nums else None


@mcp.tool(
    name="plan_trip_overview",
    description="一键生成完整旅行规划：天气+按天行程(景点分天)+美食+酒店+交通+预算",
)
def plan_trip_overview(
    city: str,
    days: int = 3,
    people: int = 2,
    budget_level: str = "mid",
    themes: str = "景点,美食",
    from_city: str = "",
    city_count: int = 1,
    date: str = "",
    must_have: str = "",
) -> str:
    """
    一键生成旅行规划草案（并行调用 API，5-8 秒完成）。
    包含：天气 + 景点 + 美食 + 酒店 + 交通 + 预算。
    must_have：用户勾选的必去景点（逗号分隔），强制纳入按天行程。
    根据 themes 动态裁剪——不需要的模块不调 API。
    city_count：行程涉及的城市数量，用于多城市预算估算（默认 1）。
    date：出行日期 YYYY-MM-DD；提供 from_city 时据此查高铁+飞机交通对比，
          留空则默认按今天查询（建议尽量传真实出行日期）。
    """
    days = max(1, int(days))
    people = max(1, int(people))
    city_count = max(1, int(city_count))
    parts = [f"【{city} {days}日旅行规划草案】\n"]

    # 根据 themes 决定需要调用哪些 API
    themes_lower = (themes or "").lower()
    need_weather = any(kw in themes_lower for kw in ("天气", "weather", "概览", "overview", ""))
    need_scenic = any(kw in themes_lower for kw in ("景点", "scenic", "概览", "overview", ""))
    need_food = any(kw in themes_lower for kw in ("美食", "food", "餐厅", "吃", "概览", "overview", ""))
    need_hotel = any(kw in themes_lower for kw in ("酒店", "住宿", "hotel", "概览", "overview", ""))
    need_budget = any(kw in themes_lower for kw in ("预算", "价格", "budget", "概览", "overview", ""))
    need_guide = any(kw in themes_lower for kw in ("攻略", "guide", "概览", "overview", ""))
    need_transport = bool(from_city and from_city.strip())
    travel_date = (date or "").strip() or datetime.now().strftime("%Y-%m-%d")

    results: dict = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {}
        if need_guide:
            futures[pool.submit(search_travel_guide, city, 5)] = "guide"
        if need_weather:
            futures[pool.submit(get_weather_forecast_precise, city, min(days, 5))] = "weather"
        if need_scenic:
            # 景点改为「按天行程表」：按地理位置分到每一天，并带每天附近美食，含必去景点
            futures[pool.submit(plan_daily_itinerary, city, days, 3, need_food, must_have)] = "itinerary"
        if need_food and not need_scenic:
            futures[pool.submit(amap_poi_search, "美食", city, "", 5, 1, True)] = "food"
        if need_hotel:
            futures[pool.submit(get_hotel_reference_prices_amap, city, "酒店", 5)] = "hotel"
        if need_transport:
            # 用真实出行日期，并同时给出高铁 + 飞机对比（替代原来只查火车、且日期写死今天的逻辑）
            futures[
                pool.submit(compare_train_flight, from_city, city, travel_date, 5, 5)
            ] = "transport"

        for f in as_completed(futures):
            key = futures[f]
            try:
                results[key] = f.result(timeout=18)
            except Exception:
                logger.warning("规划子任务失败: %s", key, exc_info=True)
                results[key] = "查询失败"

    # 预算放在最后算：回填交通(最低机票价)与酒店(中位价)的真实查询结果
    if need_budget:
        hotel_real = _extract_hotel_per_night(results.get("hotel", "")) if need_hotel else None
        inter_real = _extract_min_cny(results.get("transport", "")) if need_transport else None
        results["budget"] = estimate_trip_budget(
            days, people, "flight" if need_transport else "train",
            budget_level, city_count,
            hotel_per_night_real=hotel_real,
            intercity_per_person_real=inter_real,
            from_origin=need_transport,  # 有出发地=需往返，计入 2 段城际
        )

    if "guide" in results:
        parts.append("## 📚 网络攻略要点")
        parts.append(results["guide"])
    if "weather" in results:
        parts.append("\n## 🌤️ 天气预报")
        parts.append(results["weather"])
    if "itinerary" in results:
        parts.append("\n## 🗺️ 按天行程")
        parts.append(results["itinerary"])
    if "food" in results:
        parts.append("\n## 🍜 美食推荐")
        parts.append(results["food"])
    if "hotel" in results:
        parts.append("\n## 🏨 酒店参考价")
        parts.append(results["hotel"])
    if "transport" in results:
        parts.append(f"\n## 🚄✈️ {from_city} → {city} 交通对比（{travel_date}）")
        parts.append(results["transport"])
    if "budget" in results:
        parts.append("\n## 💰 预算粗估")
        parts.append(results["budget"])
    parts.append(f"\n偏好主题：{themes}")

    logger.info("旅行规划完成: %s (%d天, %d人)", city, days, people)
    return "\n".join(parts)
"""
天气查询工具
优化：wcode_to_text 预展开为 O(1) 查找表；get_current_time 支持时区
"""
import logging
from datetime import datetime
from typing import Dict, Optional

try:
    from zoneinfo import ZoneInfo
except Exception:  # Python < 3.9 或缺少 tzdata
    ZoneInfo = None  # type: ignore

import requests

from travel_assistant.config import (
    AMAP_WEB_KEY,
    QWEATHER_API_KEY,
    QWEATHER_BEARER_TOKEN,
    QWEATHER_HOST,
)
from travel_assistant.tools.registry import mcp

logger = logging.getLogger(__name__)

# ====================== 天气码映射 ======================
_WCODE_RANGES = [
    ((0, 0), "晴"),
    ((1, 3), "多云"),
    ((45, 48), "雾"),
    ((51, 57), "小雨/毛毛雨"),
    ((61, 67), "雨"),
    ((71, 77), "雪"),
    ((80, 82), "阵雨"),
    ((85, 86), "阵雪"),
    ((95, 99), "雷暴"),
]

# 初始化时将区间展开为完整映射，运行时直接 dict.get() 实现真正 O(1) 查找
WCODE_MAP: Dict[int, str] = {
    code: text
    for (lo, hi), text in _WCODE_RANGES
    for code in range(lo, hi + 1)
}


def wcode_to_text(wcode: int) -> str:
    """将 WMO 天气码转为中文描述（查找表，O(1)）。"""
    return WCODE_MAP.get(wcode, f"未知({wcode})")


# ====================== 城市坐标获取 ======================
def get_city_coordinate(city_name: str):
    """获取城市经纬度，依次尝试：高德 → QWeather → Open-Meteo。"""
    city = city_name.strip()

    # 1) 高德地理编码
    if AMAP_WEB_KEY:
        try:
            params = {"key": AMAP_WEB_KEY, "address": city}
            resp = requests.get(
                "https://restapi.amap.com/v3/geocode/geo",
                params=params,
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if str(data.get("status")) == "1":
                geos = data.get("geocodes") or []
                if geos:
                    loc = geos[0].get("location", "")
                    if "," in loc:
                        lng, lat = loc.split(",", 1)
                        return float(lat), float(lng)
        except Exception:
            logger.debug("高德地理编码失败: %s", city, exc_info=True)

    # 2) QWeather GeoAPI
    if QWEATHER_BEARER_TOKEN or QWEATHER_API_KEY:
        try:
            url = f"{QWEATHER_HOST.rstrip('/')}/geo/v2/city/lookup"
            params: Dict = {"location": city, "range": "cn", "number": 1, "lang": "zh"}
            if QWEATHER_API_KEY:
                params["key"] = QWEATHER_API_KEY
            headers = {}
            if QWEATHER_BEARER_TOKEN:
                headers["Authorization"] = f"Bearer {QWEATHER_BEARER_TOKEN}"
            resp = requests.get(url, params=params, headers=headers, timeout=10)
            resp.raise_for_status()
            data = resp.json()
            if str(data.get("code")) == "200":
                locs = data.get("location") or []
                if locs:
                    loc = locs[0]
                    return float(loc["lat"]), float(loc["lon"])
        except Exception:
            logger.debug("QWeather 地理编码失败: %s", city, exc_info=True)

    # 3) Open-Meteo 兜底
    try:
        for lang in ("zh", "en"):
            resp = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": city, "count": 1, "language": lang},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("results"):
                loc = data["results"][0]
                return loc.get("latitude"), loc.get("longitude")
    except Exception:
        logger.debug("Open-Meteo 地理编码失败: %s", city, exc_info=True)

    return None, None


# ====================== 天气预报 ======================
@mcp.tool(
    name="get_current_time",
    description="获取指定时区的当前时间（默认北京时间 Asia/Shanghai）",
    params={"timezone": "IANA 时区名，如 Asia/Shanghai、America/New_York"},
)
def get_current_time(timezone: str = "Asia/Shanghai") -> str:
    tz_name = timezone or "Asia/Shanghai"
    if ZoneInfo is not None:
        try:
            now = datetime.now(ZoneInfo(tz_name))
            return f"当前时间（{tz_name}）：{now.strftime('%Y-%m-%d %H:%M:%S %Z')}"
        except Exception:
            logger.debug("无法解析时区 %s，回退本地时间", tz_name, exc_info=True)
    now = datetime.now()
    return f"当前时间（本地，未能解析时区 {tz_name}）：{now.strftime('%Y-%m-%d %H:%M:%S')}"


@mcp.tool(
    name="get_weather_forecast",
    description="查询未来1–16天天气预报（Open-Meteo），中文城市名，默认7天",
)
def get_weather_forecast(city: str, days: int = 7) -> str:
    if not (1 <= days <= 16):
        return "天数只能在 1–16 之间"
    lat, lon = get_city_coordinate(city)
    if lat is None or lon is None:
        return f"无法识别城市：{city}，请输入正确的中文城市名（如：北京、上海）"
    try:
        resp = requests.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_sum",
                "forecast_days": int(days),
                "timezone": "auto",
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        daily = data["daily"]
        lines = [f"【{city} 未来{days}天预报】"]
        for i in range(int(days)):
            date_str = daily["time"][i]
            date_obj = datetime.strptime(date_str, "%Y-%m-%d")
            week = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][
                date_obj.weekday()
            ]
            max_t = daily["temperature_2m_max"][i]
            min_t = daily["temperature_2m_min"][i]
            weather = wcode_to_text(int(daily["weather_code"][i]))
            rain = daily["precipitation_sum"][i]
            lines.append(
                f"{date_str} {week}：{min_t}℃~{max_t}℃，{weather}，降水{rain}mm"
            )
        return "\n".join(lines)
    except requests.exceptions.Timeout:
        return "天气接口超时，请稍后再试"
    except Exception as e:
        logger.warning("获取天气失败: %s", city, exc_info=True)
        return f"获取天气失败：{str(e)}"


# ====================== QWeather 精度优化 ======================
def _qweather_headers() -> Dict[str, str]:
    headers = {}
    if QWEATHER_BEARER_TOKEN:
        headers["Authorization"] = f"Bearer {QWEATHER_BEARER_TOKEN}"
    return headers


def qweather_city_lookup(city: str, adm: Optional[str] = None) -> Optional[Dict]:
    if not (QWEATHER_BEARER_TOKEN or QWEATHER_API_KEY):
        return None
    url = f"{QWEATHER_HOST.rstrip('/')}/geo/v2/city/lookup"
    params = {"location": city, "range": "cn", "number": 1, "lang": "zh"}
    if adm:
        params["adm"] = adm
    if QWEATHER_API_KEY:
        params["key"] = QWEATHER_API_KEY
    try:
        resp = requests.get(
            url, params=params, headers=_qweather_headers(), timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        if str(data.get("code")) != "200":
            return None
        locs = data.get("location") or []
        return locs[0] if locs else None
    except Exception:
        logger.debug("QWeather city lookup 失败: %s", city, exc_info=True)
        return None


def qweather_daily_forecast(location_id: str, days: int = 7) -> Optional[Dict]:
    if not (QWEATHER_BEARER_TOKEN or QWEATHER_API_KEY):
        return None
    if days <= 3:
        days_code = "3d"
    elif days <= 7:
        days_code = "7d"
    elif days <= 10:
        days_code = "10d"
    elif days <= 15:
        days_code = "15d"
    else:
        days_code = "30d"
    url = f"{QWEATHER_HOST.rstrip('/')}/v7/weather/{days_code}"
    params = {"location": location_id, "lang": "zh", "unit": "m"}
    if QWEATHER_API_KEY:
        params["key"] = QWEATHER_API_KEY
    try:
        resp = requests.get(
            url, params=params, headers=_qweather_headers(), timeout=15
        )
        resp.raise_for_status()
        data = resp.json()
        return data if str(data.get("code")) == "200" else None
    except Exception:
        logger.debug("QWeather forecast 失败: %s", location_id, exc_info=True)
        return None


@mcp.tool(
    name="get_weather_forecast_precise",
    description="更准确的天气预报（优先 QWeather，回退 Open-Meteo）",
)
def get_weather_forecast_precise(
    city: str, days: int = 7, adm: Optional[str] = None
) -> str:
    if not (1 <= days <= 16):
        return "天数只能在 1–16 之间"
    try:
        loc = qweather_city_lookup(city, adm=adm)
        if loc:
            wid = loc.get("id")
            fx = qweather_daily_forecast(str(wid), days=days)
            if fx and fx.get("daily"):
                lines = [
                    f"【{loc.get('name', city)} 未来{min(days, len(fx['daily']))}天预报 - QWeather】"
                ]
                for d in fx["daily"][:days]:
                    lines.append(
                        f"{d.get('fxDate')}：{d.get('tempMin')}℃~{d.get('tempMax')}℃，"
                        f"{d.get('textDay')}（夜间{d.get('textNight')}），降水{d.get('precip')}mm，"
                        f"风{d.get('windDirDay')}{d.get('windScaleDay')}级"
                    )
                return "\n".join(lines)
    except Exception:
        logger.warning("QWeather 精确预报失败，回退 Open-Meteo", exc_info=True)
    # QWeather 未配置或不可用时，自动使用免费、无需密钥的 Open-Meteo（数据可靠，非报错）
    return "（数据源：Open-Meteo 免费预报）\n" + get_weather_forecast(city, days)


@mcp.tool(
    name="calculate",
    description="加减乘除计算器",
    params={"a": "操作数A", "b": "操作数B", "op": "运算类型"},
    enums={"op": ["add", "subtract", "multiply", "divide"]},
)
def calculate(a: float, b: float, op: str) -> str:
    if op == "add":
        return f"{a} + {b} = {a + b}"
    if op == "subtract":
        return f"{a} - {b} = {a - b}"
    if op == "multiply":
        return f"{a} * {b} = {a * b}"
    if op == "divide":
        if b == 0:
            return "错误：除数不能为0"
        return f"{a} / {b} = {a / b}"
    return "不支持的运算"
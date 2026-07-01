"""
聚合数据（国内）航班查询工具
— 接口：航班查询  GET https://apis.juhe.cn/flight/query
— 个人手机号注册+实名即可，国内航线数据准、带票价，无需翻墙

请求参数：key, departure(出发IATA三字码), arrival(到达IATA三字码),
          departureDate(YYYY-MM-DD), flightNo(可选), maxSegments(可选)
返回：聚合标准信封 {error_code, reason, result}；error_code==0 成功。
      result.flightInfo[] 每条含 airlineName/flightNo/departureName/departureTime/
      arrivalName/arrivalTime/duration/transferNum/ticketPrice 等。

注册与配置见《聚合数据注册与配置指南.md》。
"""
import logging

import requests

from travel_assistant.config import JUHE_FLIGHT_KEY
from travel_assistant.tools.cache import cache_get, cache_set, make_key
from travel_assistant.tools.registry import mcp
from travel_assistant.tools.utils import resolve_iata

logger = logging.getLogger(__name__)

_FLIGHT_API = "https://apis.juhe.cn/flight/query"


def _to_float(x, default=float("inf")) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


@mcp.tool(
    name="get_flights_juhe",
    description="查询国内航班时刻与票价（聚合数据），按票价升序返回并标注最低价",
)
def get_flights_juhe(
    from_city: str,
    to_city: str,
    date: str,
    top_n: int = 8,
) -> str:
    """from_city/to_city 支持中文城市名或三字码；date 格式 YYYY-MM-DD。"""
    if not JUHE_FLIGHT_KEY:
        return (
            "未配置聚合数据航班密钥（JUHE_FLIGHT_KEY）。"
            "请在 .env 中配置后重启，参见《聚合数据注册与配置指南.md》。"
        )

    org = resolve_iata(from_city)
    dst = resolve_iata(to_city)
    if not org or not dst:
        return f"无法识别出发/到达城市的三字码：{from_city}->{to_city}（可直接传如 PEK/SHA）"

    # 缓存命中（10 分钟）：省聚合免费次数，避免重复查询
    ckey = make_key("juhe_flight", [org, dst, date, int(top_n)])
    cached = cache_get(ckey)
    if cached is not None:
        return cached

    try:
        resp = requests.get(
            _FLIGHT_API,
            params={
                "key": JUHE_FLIGHT_KEY,
                "departure": org,
                "arrival": dst,
                "departureDate": date,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()

        if str(data.get("error_code")) != "0":
            return f"聚合数据航班查询失败：{data.get('reason') or data.get('error_code')}"

        flights = ((data.get("result") or {}).get("flightInfo")) or []
        if not flights:
            return f"未查到 {from_city}({org})→{to_city}({dst}) {date} 的航班"

        # 同一航班常以多家代码共享(isCodeShare)重复出现，优先保留实际承运航班，去重降噪
        operating = [f for f in flights if not f.get("isCodeShare")]
        shown = operating if operating else flights

        shown.sort(key=lambda f: _to_float(f.get("ticketPrice")))

        lines = [
            f"【国内航班 - 聚合数据】{from_city}({org})→{to_city}({dst}) {date}"
            f"（按票价升序，前{min(len(shown), int(top_n))}条）"
        ]
        for i, f in enumerate(shown[: int(top_n)], 1):
            air = f.get("airlineName") or f.get("airline") or ""
            no = f.get("flightNo") or "--"
            dep_port = f.get("departureName") or f.get("departure") or ""
            arr_port = f.get("arrivalName") or f.get("arrival") or ""
            dep_t = f.get("departureTime") or ""
            arr_t = f.get("arrivalTime") or ""
            dur = f.get("duration") or ""
            price = f.get("ticketPrice")
            transfer = f.get("transferNum") or 0
            stop_txt = "直飞" if int(transfer or 0) <= 1 else f"中转{int(transfer) - 1}"
            price_txt = f"￥{price}" if price not in (None, "", 0) else "票价以航司为准"
            tag = " 💰最便宜" if i == 1 else ""
            lines.append(
                f"{i}. {air}{no}｜{dep_port}{dep_t}→{arr_port}{arr_t}｜{dur}｜{stop_txt}｜{price_txt}{tag}"
            )
        lines.append("（数据来自聚合数据，下单前以航司/OTA 实时价为准）")
        result = "\n".join(lines)
        cache_set(ckey, result, ttl=600)  # 仅缓存成功结果 10 分钟
        return result
    except Exception as e:
        logger.warning("聚合数据航班查询异常", exc_info=True)
        return f"国内航班查询异常：{e}"

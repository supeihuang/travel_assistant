"""
交通查询工具
— 12306 火车票（站名缓存 7 天 TTL + 日志，票价并行查询）
— Amadeus 航班报价（Token 复用）

通用工具函数（IATA 映射 / Amadeus Token）已抽取至 tools/utils.py，
避免 hotel.py → transport.py 的循环导入风险。
"""
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Dict, List, Optional

import requests

from travel_assistant.config import (
    AMADEUS_BASE_URL,
    CACHE_DIR,
)
from travel_assistant.core.app_state import get_state
from travel_assistant.tools.registry import mcp
# 从共享工具导入（保留同名以兼容旧引用）
from travel_assistant.tools.utils import (
    _IATA_MAP,
    _city_to_iata,
    _is_iata,
    amadeus_get_token,
)

logger = logging.getLogger(__name__)

_STATION_CACHE_TTL = 7 * 86400  # 7 天

# 同名车站的其它编码（name -> {code, ...}），供排查/向 LLM 提示歧义
_station_alternates: Dict[str, set] = {}


# ====================== 12306 站名缓存 ======================
def load_12306_station_map(force_refresh: bool = False) -> Dict[str, str]:
    """加载 12306 站名→编码映射。带 7 天 TTL 缓存。"""
    state = get_state()
    now = time.time()

    # 检查缓存是否有效
    if (
        not force_refresh
        and state.station_cache is not None
        and state.station_cache
    ):
        return state.station_cache

    # 尝试从本地文件加载
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / "12306_stations.json"
    if cache_file.exists() and not force_refresh:
        try:
            mtime = cache_file.stat().st_mtime
            if now - mtime < _STATION_CACHE_TTL:
                state.station_cache = json.loads(
                    cache_file.read_text(encoding="utf-8")
                )
                if isinstance(state.station_cache, dict) and state.station_cache:
                    return state.station_cache
        except Exception:
            logger.debug("12306 站名缓存文件读取失败，将重新请求", exc_info=True)

    # 从 12306 拉取
    try:
        r = requests.get(
            "https://kyfw.12306.cn/otn/resources/js/framework/station_name.js",
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://kyfw.12306.cn/otn/leftTicket/init",
            },
            timeout=20,
        )
        r.raise_for_status()
        pairs = re.findall(r"([\u4e00-\u9fa5]+)\|([A-Z]+)", r.text)
        state.station_cache = {}
        _station_alternates.clear()
        for name, code in pairs:
            existing = state.station_cache.get(name)
            if existing is None:
                # \u9996\u6b21\u51fa\u73b0\uff1a\u4f5c\u4e3a\u8be5\u7ad9\u540d\u7684\u4e3b\u7f16\u7801
                state.station_cache[name] = code
            elif existing != code:
                # \u540c\u540d\u4e0d\u540c\u7801\uff08\u5982\u540c\u540d\u8f66\u7ad9\uff09\uff1a\u4fdd\u7559\u9996\u4e2a\u4e3a\u4e3b\uff0c\u5176\u4f59\u8bb0\u5165\u5907\u9009\u4f9b\u6d88\u6b67
                _station_alternates.setdefault(name, set()).add(code)
        cache_file.write_text(
            json.dumps(state.station_cache, ensure_ascii=False), encoding="utf-8"
        )
        logger.info("12306 站名缓存已更新（%d 个车站）", len(state.station_cache))
        return state.station_cache
    except Exception:
        logger.warning("12306 站名加载失败", exc_info=True)
        return state.station_cache or {}


def _resolve_12306_station_code(name_or_code: str) -> Optional[str]:
    s = (name_or_code or "").strip()
    if not s:
        return None
    if len(s) == 3 and s.isalpha() and s.upper() == s:
        return s
    return load_12306_station_map().get(s)


def _query_train_price(parts: list, date: str, headers: dict, cookies: dict) -> str:
    """查询单趟车的票价文本（供并行调用）。失败返回空串。"""
    try:
        pr = requests.get(
            "https://kyfw.12306.cn/otn/leftTicket/queryTicketPrice",
            params={
                "train_no": parts[2],
                "from_station_no": parts[16],
                "to_station_no": parts[17],
                "seat_types": parts[35],
                "train_date": date,
            },
            headers=headers,
            cookies=cookies,
            timeout=15,
        )
        pr.raise_for_status()
        pd_data = pr.json()
        pd = (pd_data.get("data") or {}) if isinstance(pd_data, dict) else {}
        price_parts = []
        for code, label in [
            ("A9", "商务"), ("M", "一等"), ("O", "二等"),
            ("A4", "软卧"), ("A3", "硬卧"), ("A1", "硬座"), ("WZ", "无座"),
        ]:
            v = pd.get(code)
            if v is not None:
                price_parts.append(f"{label}{v}")
        if price_parts:
            return "；票价：" + "，".join(price_parts)
    except Exception:
        logger.debug("12306 票价查询失败", exc_info=True)
    return ""


@mcp.tool(
    name="get_train_tickets_12306",
    description="查询 12306 高铁/火车余票和票价",
)
def get_train_tickets_12306(
    from_city: str, to_city: str, date: str, top_n: int = 10, include_price: bool = True
) -> str:
    fc = _resolve_12306_station_code(from_city)
    tc = _resolve_12306_station_code(to_city)
    if not fc or not tc:
        return f"无法识别车站：{from_city}->{to_city}，请使用标准站名（如：北京、上海虹桥、厦门）"

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        ),
        "Referer": "https://kyfw.12306.cn/otn/leftTicket/init",
        "Accept": "application/json, text/javascript, */*; q=0.01",
    }
    cookies = {
        "_jc_save_fromStation": requests.utils.quote(f"{from_city},{fc}"),
        "_jc_save_toStation": requests.utils.quote(f"{to_city},{tc}"),
        "_jc_save_fromDate": date,
    }

    try:
        # 12306 偶发返回非 JSON（反爬/限流），重试一次再判定不可用
        raw = None
        for attempt in range(2):
            resp = requests.get(
                "https://kyfw.12306.cn/otn/leftTicket/queryZ",
                params={
                    "leftTicketDTO.train_date": date,
                    "leftTicketDTO.from_station": fc,
                    "leftTicketDTO.to_station": tc,
                    "purpose_codes": "ADULT",
                },
                headers=headers,
                cookies=cookies,
                timeout=12,
            )
            resp.raise_for_status()
            try:
                raw = resp.json()
                break
            except Exception:
                if attempt == 0:
                    time.sleep(0.4)
                    continue
                return "12306 接口暂时不可用（返回非 JSON 数据），请稍后重试或访问 12306.cn 查询"

        data = raw.get("data") or {}
        if isinstance(data, str):
            return f"12306 查询失败：{data}"
        rows = data.get("result") or []
        mapp = data.get("map") or {}
        if not rows:
            return f"未查询到 {from_city}→{to_city} {date} 的列车班次，可能日期较远尚未放票"

        def _seat(v):
            return (v or "").strip() or "--"

        # 先筛选出要展示的有效车次（非停运），最多 top_n 条
        shown_rows: List[list] = []
        for row in rows:
            parts = row.split("|")
            if "列车停运" in parts:
                continue
            shown_rows.append(parts)
            if len(shown_rows) >= int(top_n):
                break

        # 票价查询：并行获取，避免逐条串行的 N 次 HTTP 往返
        price_texts: List[str] = ["" for _ in shown_rows]
        if include_price and shown_rows:
            with ThreadPoolExecutor(max_workers=min(8, len(shown_rows))) as pool:
                price_texts = list(
                    pool.map(
                        lambda parts: _query_train_price(parts, date, headers, cookies),
                        shown_rows,
                    )
                )

        lines = [f"【12306 余票】{from_city}→{to_city} {date}（展示前{top_n}条）"]
        for parts, price_text in zip(shown_rows, price_texts):
            train_code = parts[3]
            from_name = mapp.get(parts[6], from_city)
            to_name = mapp.get(parts[7], to_city)
            start_time = parts[8]
            arrive_time = parts[9]
            duration = parts[10]
            sw, yd, ed = _seat(parts[32]), _seat(parts[31]), _seat(parts[30])
            rw, yw, yz, wz = (
                _seat(parts[23]),
                _seat(parts[28]),
                _seat(parts[29]),
                _seat(parts[26]),
            )
            lines.append(
                f"{train_code} {from_name}→{to_name} {start_time}-{arrive_time} "
                f"历时{duration}｜商务{sw} 一等{yd} 二等{ed} 软卧{rw} 硬卧{yw} 硬座{yz} 无座{wz}{price_text}"
            )
        return "\n".join(lines)
    except requests.exceptions.Timeout:
        return "12306 接口超时，请稍后再试"
    except Exception as e:
        logger.warning("12306 查询失败: %s -> %s", from_city, to_city, exc_info=True)
        return f"查询 12306 失败：{e}"


# ====================== Amadeus 航班 ======================
# amadeus_get_token / _city_to_iata / _is_iata 已迁移至 tools/utils.py 并在文件头部导入。


@mcp.tool(
    name="get_flight_offers_amadeus",
    description="查询航班报价（需要 Amadeus API 密钥）",
)
def get_flight_offers_amadeus(
    origin: str,
    destination: str,
    date: str,
    adults: int = 1,
    top_n: int = 5,
    currency: str = "CNY",
) -> str:
    tok = amadeus_get_token()
    if not tok:
        return "未配置 Amadeus 密钥，无法查询航班报价。"

    o = (
        origin.strip().upper()
        if _is_iata(origin)
        else (_city_to_iata(origin) or "")
    )
    d = (
        destination.strip().upper()
        if _is_iata(destination)
        else (_city_to_iata(destination) or "")
    )
    if not o or not d:
        return "无法识别出发/到达机场三字码（IATA）。"

    try:
        resp = requests.get(
            f"{AMADEUS_BASE_URL.rstrip('/')}/v2/shopping/flight-offers",
            params={
                "originLocationCode": o,
                "destinationLocationCode": d,
                "departureDate": date,
                "adults": int(adults),
                "max": int(max(1, min(top_n, 20))),
                "currencyCode": currency,
            },
            headers={"Authorization": f"Bearer {tok}"},
            timeout=30,
        )
        resp.raise_for_status()
        offers = resp.json().get("data") or []
        if not offers:
            return f"未查到航班报价：{origin}->{destination} {date}"

        lines = [
            f"【航班报价 - Amadeus】{origin}->{destination} {date}（展示前{top_n}条）"
        ]
        for off in offers[: int(top_n)]:
            price = (off.get("price") or {}).get("total")
            segs = (
                ((off.get("itineraries") or [{}])[0].get("segments") or [])
                if off.get("itineraries")
                else []
            )
            if segs:
                dep = segs[0].get("departure", {}).get("at", "")
                arr = segs[-1].get("arrival", {}).get("at", "")
                carriers = ",".join(
                    sorted(
                        {
                            s.get("carrierCode", "")
                            for s in segs
                            if s.get("carrierCode")
                        }
                    )
                )
                stops = max(0, len(segs) - 1)
                lines.append(
                    f"{dep} -> {arr}｜航司{carriers}｜经停{stops}｜总价{price}{currency}"
                )
            else:
                lines.append(f"总价{price}{currency}")
        return "\n".join(lines)
    except Exception as e:
        logger.warning("Amadeus 航班查询失败", exc_info=True)
        return f"查询航班报价失败：{e}"


# ====================== 高铁 vs 飞机 时刻表对比 ======================
@mcp.tool(
    name="compare_train_flight",
    description=(
        "高铁与飞机时刻表对比：同时查询 12306 高铁余票和 Amadeus 航班报价，"
        "并排返回两种方式的班次/出发到达时间/历时/价格，供出行交通方式选择对比"
    ),
)
def compare_train_flight(
    from_city: str,
    to_city: str,
    date: str,
    train_top_n: int = 6,
    flight_top_n: int = 6,
) -> str:
    """并行查询高铁与航班，返回对比用的两段时刻表。"""
    # 两个查询互相独立，并行执行以缩短总耗时。
    # 飞机改用国内可个人注册的聚合数据（替代已下线/无法注册的国外源）。
    from travel_assistant.tools.juhe_flight import get_flights_juhe

    with ThreadPoolExecutor(max_workers=2) as pool:
        train_future = pool.submit(
            get_train_tickets_12306, from_city, to_city, date, train_top_n, True
        )
        flight_future = pool.submit(
            get_flights_juhe, from_city, to_city, date, flight_top_n
        )
        try:
            train_text = train_future.result()
        except Exception as e:
            logger.warning("对比-高铁查询异常", exc_info=True)
            train_text = f"高铁查询异常：{e}"
        try:
            flight_text = flight_future.result()
        except Exception as e:
            logger.warning("对比-航班查询异常", exc_info=True)
            flight_text = f"航班查询异常：{e}"

    return (
        f"【交通方式对比】{from_city} → {to_city}　{date}\n\n"
        f"========== 🚄 高铁 ==========\n{train_text}\n\n"
        f"========== ✈️ 飞机 ==========\n{flight_text}\n\n"
        "—— 以上为两种方式的实时时刻表，请据此整理成对比表（列出：方式、车次/航班、"
        "出发-到达时间、历时、参考价格），并结合总耗时、价格、市区到车站/机场的通勤时间，"
        "给出适合该用户的交通方式建议。"
        "**若推荐高铁/动车，必须指明具体车次（如 G1234/D2287）、出发到达时间与建议座位档位及票价；**"
        "若推荐飞机，指明航班号、起降时间与票价。"
    )
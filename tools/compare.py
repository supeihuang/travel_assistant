"""
跨数据源比价聚合工具
— find_best_flight：并行查询 Travelpayouts(聚合OTA) + RapidAPI(Skyscanner)，横向找最便宜机票
— find_best_hotel：并行查询 Travelpayouts(Hotellook) + RapidAPI(Booking) + 高德参考价，横向找最便宜酒店

设计：复用各单源工具（它们各自处理“未配置/异常”并返回字符串），
本模块只负责并行调度 + 汇总，再由大模型横向对比挑出全局最低价。
放在独立模块，避免 transport/hotel/travelpayouts/rapidapi 之间的循环导入。

注：原第二数据源 Amadeus 自助门户已于 2026-07 下线，已切换为 RapidAPI。
"""
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from travel_assistant.tools.registry import mcp
from travel_assistant.tools.juhe_flight import get_flights_juhe
from travel_assistant.tools.rapidapi_travel import (
    search_flights_rapidapi,
    search_hotels_rapidapi,
)
from travel_assistant.tools.travelpayouts import (
    search_cheapest_flight,
    search_cheapest_hotel,
)
from travel_assistant.tools.hotel import get_hotel_reference_prices_amap

logger = logging.getLogger(__name__)


def _safe(func, *args):
    """调用单源工具，捕获异常并返回字符串，保证某一源失败不影响整体。"""
    try:
        return func(*args)
    except Exception as e:
        logger.warning("跨源比价-子查询异常：%s", getattr(func, "__name__", func), exc_info=True)
        return f"（该数据源查询异常：{e}）"


# ====================== 机票：跨源找最便宜 ======================
@mcp.tool(
    name="find_best_flight",
    description=(
        "跨数据源找最便宜机票：并行查询聚合数据(国内) + Travelpayouts + RapidAPI，"
        "汇总各源报价由模型横向对比，挑出全局最低价。仅配置其中一个源也能用。"
    ),
)
def find_best_flight(
    from_city: str,
    to_city: str,
    date: str,
    return_date: Optional[str] = None,
    currency: str = "CNY",
    top_n: int = 6,
) -> str:
    """date 支持 YYYY-MM-DD；return_date 留空为单程。"""
    cur = (currency or "CNY").upper()
    with ThreadPoolExecutor(max_workers=3) as pool:
        juhe_future = pool.submit(
            _safe, get_flights_juhe, from_city, to_city, date, top_n,
        )
        tp_future = pool.submit(
            _safe, search_cheapest_flight,
            from_city, to_city, date, return_date, cur.lower(), top_n,
        )
        rapid_future = pool.submit(
            _safe, search_flights_rapidapi,
            from_city, to_city, date, cur, 1, top_n,
        )
        juhe_text = juhe_future.result()
        tp_text = tp_future.result()
        rapid_text = rapid_future.result()

    return (
        f"【跨源机票比价】{from_city} → {to_city}　{date}"
        f"{('　返程' + return_date) if return_date else '　单程'}\n\n"
        f"========== 数据源A：聚合数据(国内) ==========\n{juhe_text}\n\n"
        f"========== 数据源B：Travelpayouts(聚合OTA) ==========\n{tp_text}\n\n"
        f"========== 数据源C：RapidAPI(Skyscanner) ==========\n{rapid_text}\n\n"
        "—— 以上为各数据源的报价（显示“未配置”的源请忽略）。请横向对比，挑出【全局最低价】"
        "那一条，明确标注它来自哪个数据源、航班/航司与出发时间；再附上次低的 1~2 条备选。"
        "注意两源可能币种或口径不同，统一换算到人民币口径后再比较。"
    )


# ====================== 酒店：跨源找最便宜 ======================
@mcp.tool(
    name="find_best_hotel",
    description=(
        "跨数据源找最便宜酒店：并行查询 Travelpayouts(Hotellook) 与 Amadeus，"
        "并附高德参考价，由模型横向对比挑出全局最低价"
    ),
)
def find_best_hotel(
    city: str,
    check_in: str,
    check_out: str,
    currency: str = "CNY",
    top_n: int = 6,
) -> str:
    """check_in / check_out 格式 YYYY-MM-DD。"""
    cur = (currency or "CNY").upper()
    with ThreadPoolExecutor(max_workers=3) as pool:
        tp_future = pool.submit(
            _safe, search_cheapest_hotel,
            city, check_in, check_out, cur.lower(), top_n,
        )
        rapid_future = pool.submit(
            _safe, search_hotels_rapidapi,
            city, check_in, check_out, cur, 2, 1, top_n,
        )
        amap_future = pool.submit(
            _safe, get_hotel_reference_prices_amap, city,
        )
        tp_text = tp_future.result()
        rapid_text = rapid_future.result()
        amap_text = amap_future.result()

    return (
        f"【跨源酒店比价】{city}　{check_in} ~ {check_out}\n\n"
        f"========== 数据源A：Travelpayouts/Hotellook(聚合OTA) ==========\n{tp_text}\n\n"
        f"========== 数据源B：RapidAPI(Booking.com) ==========\n{rapid_text}\n\n"
        f"========== 参考：高德 POI 参考价 ==========\n{amap_text}\n\n"
        "—— 以上为多个数据源的酒店报价。请横向对比 A、B 两源的实际报价，挑出【全局最低价】"
        "那一家，标注来自哪个数据源、酒店名与星级；高德参考价仅用于判断整体价位是否合理。"
        "统一换算到人民币口径后再比较，并给出 1~2 条性价比备选。"
    )

"""
纯逻辑单元测试（不依赖外部 API）。
运行： python travel_assistant/tests/test_logic.py
覆盖：预算计算、价格抽取、地理聚类、TTL 缓存、导出辅助、emoji 清理。
"""
import os
import sys

# 让测试能 import travel_assistant 包
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from travel_assistant.tools import budget as B
from travel_assistant.tools.cache import cache_get, cache_set, make_key
from travel_assistant.core import export as E

_passed = 0
_failed = 0


def check(name, cond):
    global _passed, _failed
    if cond:
        _passed += 1
        print(f"  PASS  {name}")
    else:
        _failed += 1
        print(f"  FAIL  {name}")


def test_budget():
    # 真实机票价：单城往返 = 2 段，690*2*2=2760
    r = B.estimate_trip_budget(3, 2, "flight", "mid", 1,
                               intercity_per_person_real=690, from_origin=True)
    check("budget 真实价往返计入", "2760" in r and "真实查价" in r)
    # 纯本地玩：城际为 0
    r2 = B.estimate_trip_budget(3, 2, "train", "mid", 1, from_origin=False)
    check("budget 本地玩城际为0", "城际交通≈0" in r2)


def test_price_extract():
    check("抽取最低机票价", B._extract_min_cny("航司A ￥790\n航司B ￥690") == 690.0)
    check("抽取酒店中位价", B._extract_hotel_per_night("P25≈300，中位≈480，P75≈700 元") == 480.0)
    check("无价返回None", B._extract_min_cny("没有价格的文本") is None)


def test_cluster():
    spots = [{"name": f"s{i}", "lng": float(i), "lat": 0.0} for i in range(6)]
    groups, direction = B._cluster_by_geo(spots, 3)
    total = sum(len(g) for g in groups)
    check("聚类分组数=天数", len(groups) == 3)
    check("聚类不丢点", total == 6)
    check("聚类方向标注", direction in ("由西向东", "由南向北"))


def test_cache():
    k = make_key("t", ["a", 1])
    cache_set(k, "hello", ttl=60)
    check("缓存命中", cache_get(k) == "hello")
    cache_set(k, "x", ttl=-1)  # 立即过期
    check("缓存过期失效", cache_get(k) is None)
    check("缓存未命中返回None", cache_get("nope") is None)


def test_export_helpers():
    check("strip_emoji 去掉表情", E._strip_emoji("故宫✈️🚄博物院") == "故宫博物院")
    check("safe_name ASCII化", E._safe_name("苏培煌") == "user")
    check("safe_name 保留字母数字", E._safe_name("user_01") == "user_01")
    hist = [
        {"role": "user", "content": "随便聊"},
        {"role": "assistant", "content": "【北京3日规划】按天行程+预算+景点"},
        {"role": "user", "content": "谢谢"},
        {"role": "assistant", "content": "不客气"},
    ]
    plan = E._last_plan_text(hist)
    check("导出锁定最近规划而非闲聊", "规划" in plan and "不客气" != plan)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for fn in (test_budget, test_price_extract, test_cluster, test_cache, test_export_helpers):
        print(f"[{fn.__name__}]")
        fn()
    print(f"\n结果：{_passed} 通过 / {_failed} 失败")
    sys.exit(1 if _failed else 0)

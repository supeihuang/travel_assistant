# RapidAPI 注册与配置指南（机票/酒店，替代已下线的 Amadeus）

Amadeus 自助开发者门户已暂停新用户注册、并将于 2026‑07 彻底下线，因此跨源比价的「第二数据源」
已切换为 **RapidAPI**。RapidAPI 是一个 API 市场，**一个账号一把 key** 即可订阅多个第三方 API，个人可注册、带免费额度。

本项目默认对接两个高人气免费列表：
- **机票**：`sky-scrapper`（Skyscanner 数据）
- **酒店**：`booking-com15`（Booking.com 数据）

---

## 一、注册并拿 Key（约 5 分钟）

1. 打开 👉 https://rapidapi.com ，点右上角 **Sign Up**，用邮箱/Google/GitHub 注册并登录。
2. 注册后你就有了一把全局 **RapidAPI Key**（在任意 API 页面的 “Code Snippets” 里能看到
   `X-RapidAPI-Key: xxxxxxxx`，整个账号通用）。

---

## 二、订阅两个 API（都选 Free 套餐）

### 机票：sky-scrapper
1. 打开 👉 https://rapidapi.com/apiheya/api/sky-scrapper
2. 点 **Subscribe to Test** → 选 **Basic（Free，$0）** → 确认订阅。
3. 免费档通常有每月免费调用额度，够开发演示。

### 酒店：booking-com15
1. 打开 👉 https://rapidapi.com/DataCrawler/api/booking-com15
2. 同样点 **Subscribe** → 选 **Basic（Free）** → 确认。

> 两个 API 共用你账号的同一把 Key，**不用分别拿 key**，只是要各自点一次 Subscribe 开通。

---

## 三、把 Key 填进项目

打开 [.env](.env)，填这一行（HOST 两行保持默认即可）：

```dotenv
RAPIDAPI_KEY=你的_RapidAPI_Key
RAPIDAPI_FLIGHT_HOST=sky-scrapper.p.rapidapi.com
RAPIDAPI_HOTEL_HOST=booking-com15.p.rapidapi.com
```

> 如果你想换别的机票/酒店列表，只改对应 HOST 即可；但不同列表响应字段可能不同，
> 那时需要同步微调 [tools/rapidapi_travel.py](tools/rapidapi_travel.py) 里的字段路径（代码里已注明位置）。

---

## 四、重启并验证

1. 重启：
   ```powershell
   cd E:\建信工作内容\travel_assistant\travel_assistant
   python -m travel_assistant.ui.app
   ```
2. 启动日志中**不再**出现 “RAPIDAPI（机票/酒店比价）… 未设置” 即配好。
3. 浏览器 http://localhost:7860 问一句：
   > 「7月10日 上海到北京 帮我找全网最便宜的机票」

   Agent 会调跨源工具 `find_best_flight`，同时跑 Travelpayouts + RapidAPI 两源并标出全局最低价。

---

## 五、对应工具

| 工具 | 数据源 | 文件 |
|---|---|---|
| `search_flights_rapidapi` | RapidAPI / sky-scrapper | [tools/rapidapi_travel.py](tools/rapidapi_travel.py) |
| `search_hotels_rapidapi` | RapidAPI / booking-com15 | 同上 |
| `find_best_flight` ⭐跨源 | Travelpayouts + RapidAPI | [tools/compare.py](tools/compare.py) |
| `find_best_hotel` ⭐跨源 | Travelpayouts + RapidAPI + 高德参考 | 同上 |

---

## 六、常见问题

| 现象 | 原因 / 解决 |
|---|---|
| 提示「未配置 RapidAPI 密钥」 | key 没填/没重启。 |
| 返回「无法解析机场/城市」 | 该 API 没匹配到地点，换更通用的城市名或英文名再试。 |
| 报 403 / “not subscribed” | 对应 API 没点 Subscribe，或免费额度用完（次月恢复）。 |
| 字段对不上、价格为 `--` | 你订阅的列表与默认列表响应结构不同，按 `rapidapi_travel.py` 注释微调字段路径。 |

---

## 七、安全提醒

- `.env` 已在 [.gitignore](.gitignore) 中，不会提交。
- RapidAPI Key 不要外泄；如泄露可在 RapidAPI 控制台 **Security → Regenerate** 重置。

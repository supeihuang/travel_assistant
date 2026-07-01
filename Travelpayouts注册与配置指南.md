# Travelpayouts 注册与配置指南（机票/酒店聚合比价）

本项目的「💸 最便宜机票比价」「🏷️ 最便宜酒店比价」由 Travelpayouts 提供数据。
它**已经聚合了多家 OTA 的报价**（机票来自 Aviasales，酒店来自 Hotellook，覆盖 Booking/Agoda/携程等），
所以你不用自己挨个对接携程/去哪儿/飞猪，**一个 token 就能做跨平台比价**。个人邮箱即可注册，全程**免费**。

---

## 一、能力与局限

- ✅ 个人可注册，免费拿 token；走联盟（affiliate）返佣模式，不收你钱。
- ✅ 机票/酒店**一个账号通用**，已替你聚合多家最低价。
- ⚠️ 数据来自**聚合缓存**，是「近期最低参考价」，不是某一秒的实时下单价；下单仍以 OTA 实时页为准。
- ⚠️ **国际线路和热门城市覆盖最好**，纯国内中小城市/连锁酒店覆盖不如携程全。这是免费聚合源的固有限制。

---

## 二、注册步骤（约 5 分钟）

1. 打开 👉 https://www.travelpayouts.com ，点 **Sign up / 注册**，用邮箱注册并去邮箱激活。
2. 登录后进入后台 Dashboard。
3. 左侧找到 **Tools → API access tokens**（或 “Developers / API” 入口）。
4. 复制你的 **API token**（一长串字符）→ 对应项目的 `TRAVELPAYOUTS_TOKEN`。
5. （选填）在 **Tools → Affiliate / Marker** 里能看到你的 **marker（联盟号，纯数字）** → 对应 `TRAVELPAYOUTS_MARKER`。
   - 不填也能查数据；填了之后产生的下单才会计入你的返佣。比价功能本身**只用到 token**。

---

## 三、把凭证填进项目

打开 [.env](.env)，找到这两行填入（**等号后不要空格、不要引号**）：

```dotenv
TRAVELPAYOUTS_TOKEN=你复制的_token
TRAVELPAYOUTS_MARKER=你的联盟号_可留空
```

> 没有 `.env` 就把 [.env.example](.env.example) 复制改名为 `.env` 再填。

---

## 四、重启并验证

1. 重启应用：

   ```powershell
   cd E:\建信工作内容\travel_assistant\travel_assistant
   python -m travel_assistant.ui.app
   ```

2. 看启动日志：配好后**不再**出现 “TRAVELPAYOUTS（机票/酒店比价）… 未设置” 警告
   （校验见 [config.py](config.py) 的 `validate_config`）。

3. 浏览器打开 http://localhost:7860，问一句实测：
   > 「帮我找 7月10日 上海到北京 最便宜的机票」
   > 「7月10日到7月12日 北京 最便宜的酒店」

   能返回按价格升序、并标「💰最便宜」的列表，即配通。

---

## 五、对应工具与参数

均在 [tools/travelpayouts.py](tools/travelpayouts.py)：

| 工具 | 关键参数 | 说明 |
|---|---|---|
| `search_cheapest_flight` | `from_city, to_city, date, return_date?, currency=cny, top_n=8` | `date` 可传 `YYYY-MM-DD`（指定日）或 `YYYY-MM`（整月找最低）；`return_date` 留空=单程 |
| `search_cheapest_hotel` | `city, check_in, check_out, currency=cny, top_n=8` | 日期格式 `YYYY-MM-DD`；城市支持中/英文名 |

> 机票出发/到达城市会先经 [tools/utils.py](tools/utils.py) 的 `resolve_iata` 转成三字码，
> 目前内置常见城市映射；冷门城市可直接传 IATA 三字码（如 `PEK`）。

---

## 六、常见问题

| 现象 | 原因 / 解决 |
|---|---|
| 提示「未配置 Travelpayouts 令牌」 | token 没填/没保存/没重启。 |
| 机票返回「无法识别 IATA 三字码」 | 城市不在内置映射里，直接用三字码，或在 `utils.py` 的 `_IATA_MAP` 补一条。 |
| 查国内小城市结果为空 | 聚合源覆盖有限，属正常；换大城市或用项目里的 12306/高德工具兜底。 |
| 价格币种不对 | 工具默认 `currency=cny`，可在对话里指定其它币种。 |

---

## 七、安全提醒

- `.env` 已在 [.gitignore](.gitignore) 中，不会被提交。
- token 不要贴到聊天、截图、公开仓库；泄露后回 Travelpayouts 后台重置即可。

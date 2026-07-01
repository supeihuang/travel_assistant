# Amadeus 免费密钥申请 + 配置指南

本项目的「✈️ 航班报价」和「🔀 高铁/飞机时刻表对比」功能依赖 Amadeus 的免费**测试环境（Self-Service）** API。
本文带你从注册到填好配置、跑通查询，全程**免费**。

---

## 一、为什么需要它

- 火车（12306）数据**不需要任何密钥**，开箱即用。
- 飞机数据走 Amadeus，**没配密钥时**工具会直接返回「未配置 Amadeus 密钥，无法查询航班报价」，对比表里飞机那一栏就是空的。
- 配好下面两把 key 后，飞机查询自动生效，无需改任何代码。

项目里对应的两个配置项（见 [.env](.env) 第 8~9 行）：

```
AMADEUS_API_KEY=        # 对应 Amadeus 的 API Key
AMADEUS_API_SECRET=     # 对应 Amadeus 的 API Secret
```

---

## 二、申请步骤（约 5 分钟）

1. **打开官网注册页**
   浏览器访问 👉 https://developers.amadeus.com
   点右上角 **Register**（已有账号则 Sign In）。

2. **填写注册信息**
   用邮箱注册（项目里这个邮箱即可），设置密码，勾选条款，提交。
   到邮箱点验证链接激活账号。

3. **登录后进入控制台**
   登录 → 右上角头像 → **My Self-Service Workspace**（或直接访问
   https://developers.amadeus.com/my-apps ）。

4. **创建一个 App**
   点 **Create new app**：
   - App name：随便填，例如 `travel-assistant`
   - 其余默认即可
   点 **Create**。

5. **复制两把 Key** ⭐
   创建后进入这个 App 的详情页，你会看到：
   - **API Key**     →  填到项目的 `AMADEUS_API_KEY`
   - **API Secret**  →  填到项目的 `AMADEUS_API_SECRET`
   （Secret 可能默认隐藏，点 "Show" / 眼睛图标显示，注意别泄露。）

> 💡 新建 App 默认就在 **Test（测试）环境**，免费，带每月免费调用额度，足够开发和演示用。
> 无需绑卡、无需升级 Production。

---

## 三、把 Key 填进项目

打开项目根目录下的 [.env](.env) 文件，找到这两行，把刚复制的值粘贴进去（**等号后面不要留空格、不要加引号**）：

```dotenv
AMADEUS_API_KEY=刚才复制的_API_Key
AMADEUS_API_SECRET=刚才复制的_API_Secret
```

> - 如果项目目录里还没有 `.env`，就把 [.env.example](.env.example) 复制一份改名为 `.env`，再填。
> - **测试环境地址默认就对**：项目里 `AMADEUS_BASE_URL` 默认是 `https://test.api.amadeus.com`
>   （见 [config.py:68](config.py)），用测试 Key 时**不用改**。
>   只有以后升级到正式（Production）环境，才需要在 `.env` 里加一行
>   `AMADEUS_BASE_URL=https://api.amadeus.com`。

---

## 四、重启并验证

1. **重启应用**（让 `.env` 重新加载）：

   ```powershell
   cd E:\建信工作内容\travel_assistant\travel_assistant
   python -m travel_assistant.ui.app
   ```

2. **看启动日志**：
   - 配好了 → 启动时**不再**出现 “AMADEUS（航班/酒店）… 未设置” 的警告。
   - 没配好 → 日志里会列出 `AMADEUS（航班/酒店）` 在「未设置」清单里
     （校验逻辑见 [config.py:94](config.py)）。

3. **在网页里实测**（浏览器打开 http://localhost:7860）：
   随便问一句——
   > 「6月30日北京到上海，高铁和飞机帮我对比一下」

   能返回飞机航班的出发/到达时间和报价，就说明配通了。

---

## 五、常见问题

| 现象 | 原因 / 解决 |
|---|---|
| 仍提示「未配置 Amadeus 密钥」 | `.env` 没保存、key 填错位、或应用没重启。检查后重启。 |
| 返回「查询航班报价失败」 | Key 填反（Key 和 Secret 写颠倒）、或网络访问不到 `test.api.amadeus.com`。 |
| 查国内航线结果偏少 | 测试环境数据**以国际航线为主、国内覆盖有限**，属正常现象。需要全量国内数据要走 OTA 商务合作。 |
| 报价币种不对 | 工具默认 `currency=CNY`，可在对话里指定，或改 `get_flight_offers_amadeus` 默认值。 |
| 提示额度用完 | 测试环境有每月免费上限，次月自动恢复；或新建一个 App 换 key。 |

---

## 六、安全提醒

- `.env` **已在 [.gitignore](.gitignore) 里**，不会被提交，放心填真实 key。
- 不要把 API Secret 贴到聊天、截图、公开仓库里。
- 万一泄露：回 Amadeus 控制台对应 App 点 **Regenerate**（重置）即可作废旧 key。

---

涉及代码位置速查：
- 读取 key：[config.py:68-70](config.py)
- 取 token：[tools/utils.py:50](tools/utils.py)（`/v1/security/oauth2/token`，client_credentials 模式）
- 航班查询工具：[tools/transport.py](tools/transport.py) 的 `get_flight_offers_amadeus`
- 对比工具：[tools/transport.py](tools/transport.py) 的 `compare_train_flight`

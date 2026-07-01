"""
Gradio UI 入口
— 登录/注册/修改密码/聊天/RAG 配置
— 线程化 LLM 调用 + 强制停止
— 导入所有工具模块（触发装饰器注册）
"""
from __future__ import annotations

import base64
import logging
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import List, Optional

import requests

# 确保 travel_assistant 包在 Python 路径中
# app.py 位于 travel_assistant/ui/app.py，需要到 PycharmProjects 级别才能 import travel_assistant
_project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

import gradio as gr

from travel_assistant.config import DEFAULT_USER_ID, validate_config
from travel_assistant.core.app_state import get_state
from travel_assistant.core.auth import login_user, register_user, change_password
from travel_assistant.core.agent import Agent
from travel_assistant.core.llm_client import llm, force_stop_llm
from travel_assistant.core.session import (
    get_session_options,
    init_session,
    load_sessions_for_user,
    new_chat,
    save_sessions_to_disk,
    switch_chat,
)
from travel_assistant.core.export import export_plan_pdf, export_plan_markdown, EXPORT_DIR
from travel_assistant.tools.budget import recommend_spot_choices, recommend_food_choices, recommend_spot_photos, recommend_food_choices
from travel_assistant.memory.mem0_client import mem0_add_turn, mem0_search_text
from travel_assistant.rag.vector_store import build_faiss_db, retrieve_context
from travel_assistant.tools.web_guide import ingest_travel_cases

# 本进程已自动导入过攻略的城市，避免每次规划都重复抓取/重复入库
_auto_ingested: set = set()


def _embed_images_data_uri(text: str, max_n: int = 20) -> str:
    """把方案里 ![](外链图片) 的图片**下载到服务端并改成 base64 data URI**。
    这样浏览器不再去外网取图（公司内网常拦截外部图片 CDN，导致 Load image failed），
    图片随消息内嵌、必定显示。**下载失败的图片则整段删除**，避免出现“Load image failed”的破图框。"""
    seen = []
    for u in re.findall(r"!\[[^\]]*\]\((https?://[^)]+)\)", text or ""):
        if u not in seen:
            seen.append(u)
    if not seen:
        return text

    def _dl(u):
        try:
            r = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
            if r.status_code == 200 and 0 < len(r.content) < 2_500_000:
                ct = (r.headers.get("content-type") or "").split(";")[0].strip()
                if "image" not in ct:
                    ct = "image/jpeg"  # 高德个别图返回 octet-stream，按 jpeg 处理
                return u, f"data:{ct};base64," + base64.b64encode(r.content).decode()
        except Exception:
            logger.debug("内嵌图片下载失败：%s", u, exc_info=True)
        return u, None

    results = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for u, data in pool.map(_dl, seen):
            results[u] = data

    converted = 0
    for u, data in results.items():
        if data and converted < max_n:
            text = text.replace("(" + u + ")", "(" + data + ")")
            converted += 1
        else:
            # 失败或超额：删除该图片 markdown，避免破图框
            text = re.sub(r"!\[[^\]]*\]\(" + re.escape(u) + r"\)\s*", "", text)
    return text


_PLACEHOLDER_RE = re.compile(
    r"[（(][^）)]*?(?:后续|其余|剩余|接下来|其它|其他|余下|以下|后面)[^）)]*?天[^）)]*?[）)]"
)


def _complete_missing_days(content: str, days_i: int) -> str:
    """模型偷懒用『后续X天按相同格式展开』省略时，自动调用 LLM 把缺的天数补全。
    最多补 4 轮，避免死循环。"""
    from travel_assistant.core.llm_client import llm
    if not content or days_i <= 1:
        return content
    for _ in range(4):
        nums = [int(n) for n in re.findall(r"第\s*(\d+)\s*天", content)]
        maxday = max(nums) if nums else 0
        ph = _PLACEHOLDER_RE.search(content)
        if maxday >= days_i and not ph:
            break
        if ph:  # 删掉占位句
            content = (content[:ph.start()].rstrip() + "\n" + content[ph.end():].lstrip()).strip()
        start = (maxday + 1) if maxday < days_i else days_i
        if start > days_i:
            break
        try:
            resp = llm.chat(
                [
                    {"role": "system", "content": "你是旅游规划助手，只输出行程正文，禁止任何省略/占位。"},
                    {"role": "user", "content":
                        f"已写好的前半段行程如下：\n{content[-3500:]}\n\n"
                        f"请用**完全相同的详细格式**接着写出第{start}天到第{days_i}天，"
                        "每天必须含：🌤️天气、📍当天地点顺序+地址、🚇门到门交通(几号线/上下车站/几号口出/步行/票价)、"
                        "🍜美食(餐厅+人均)、🏨当晚酒店+价格、💰当天小计。"
                        "只输出新增的这几天，不要重复前文、不要省略、不要占位、不要解释。"},
                ],
                temperature=0.4,
            )
            more = (resp["choices"][0]["message"].get("content") or "").strip()
        except Exception:
            logger.warning("补全缺失天数失败", exc_info=True)
            more = ""
        if not more:
            break
        content = content.rstrip() + "\n\n" + more
    return content


from travel_assistant.tools.registry import mcp

# 导入工具模块 — 触发 @mcp.tool 装饰器注册
import travel_assistant.tools.weather  # noqa: F401
import travel_assistant.tools.transport  # noqa: F401
import travel_assistant.tools.amap  # noqa: F401
import travel_assistant.tools.hotel  # noqa: F401
import travel_assistant.tools.budget  # noqa: F401
import travel_assistant.tools.travelpayouts  # noqa: F401
import travel_assistant.tools.rapidapi_travel  # noqa: F401
import travel_assistant.tools.juhe_flight  # noqa: F401
import travel_assistant.tools.web_guide  # noqa: F401
import travel_assistant.tools.amap_transit  # noqa: F401
import travel_assistant.tools.compare  # noqa: F401

logger = logging.getLogger(__name__)

# ====================== 工具函数 ======================
def _extract_content(content) -> str:
    """兼容 Gradio 旧格式(纯字符串)和新格式([{text,type}, ...])。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content) if content else ""


def _history_to_messages(history: List[dict], keep_last: int = 50) -> List[dict]:
    if not history:
        return []
    msgs = []
    for m in history[-keep_last:]:
        role = m.get("role")
        content = _extract_content(m.get("content", ""))
        if role in ("user", "assistant"):
            msgs.append({"role": role, "content": content})
    return msgs


def _gen_session_title(first_message: str) -> str:
    """用 LLM 为会话生成 3-8 字简短标题（六.2）。失败时回退截断。"""
    text = (first_message or "").strip()
    fallback = (text[:18] + "…") if len(text) > 18 else (text or "新对话")
    if not text:
        return "新对话"
    try:
        resp = llm.chat(
            [
                {
                    "role": "system",
                    "content": "为下面的用户提问起一个3到8个汉字的简短标题，"
                    "只输出标题本身，不要标点、引号或多余文字。",
                },
                {"role": "user", "content": text[:200]},
            ],
            temperature=0.2,
        )
        title = resp["choices"][0]["message"].get("content", "").strip()
        title = title.strip("：:\"'。 \n")
        return title[:12] if title else fallback
    except Exception:
        logger.debug("生成会话标题失败，使用回退标题", exc_info=True)
        return fallback


# ====================== UI 定义 ======================
# 注：Gradio 6.x 起 head 参数从 Blocks 构造器移到 launch()，见 main()
from travel_assistant.ui.styles import HEAD

# analytics_enabled=False：关闭遥测，避免每次启动/交互向 huggingface.co、
# api.gradio.app 发起外部 HTTP（网络受限时这些请求会拖慢界面，表现为点击后长时间转圈）
with gr.Blocks(title="AI旅游规划助手", analytics_enabled=False) as demo:
    # ===================== 登录/注册页 =====================
    with gr.Column(visible=True, elem_classes=["auth-col"]) as auth_page:
        gr.HTML("<h2>AI旅游规划助手</h2>")
        gr.HTML("<p style='text-align:center;color:#999;font-size:0.85rem;margin-bottom:16px;'>登录或注册你的账号</p>")

        auth_mode = gr.Textbox(value="login", visible=False)

        with gr.Row(elem_classes=["auth-tabs"]):
            to_login_btn = gr.Button("登录", size="sm", elem_classes=["tab-on"], scale=0, min_width=0)
            to_register_btn = gr.Button("注册", size="sm", scale=0, min_width=0)

        auth_username = gr.Textbox(label="用户名", placeholder="请输入用户名")
        auth_password = gr.Textbox(label="密码", type="password", value="", placeholder="请输入密码")
        auth_password2 = gr.Textbox(label="确认密码", type="password", value="", placeholder="仅注册时需要", visible=False)
        auth_msg = gr.HTML("")

        with gr.Row(elem_classes=["auth-btn"]):
            submit_btn = gr.Button("登 录", variant="primary")

        with gr.Row():
            forgot_pwd_btn = gr.Button("🔒 修改密码", size="sm", variant="secondary")

    # ===================== 修改密码页 =====================
    with gr.Column(visible=True, elem_classes=["auth-col"]) as change_pwd_page:
        gr.HTML("<h2 style='text-align:center;color:#333;'>🔒 修改密码</h2>")
        pwd_page_user = gr.Textbox(label="用户名")
        old_pwd = gr.Textbox(label="当前密码", type="password", value="")
        new_pwd = gr.Textbox(label="新密码（至少4个字符）", type="password", value="")
        new_pwd2 = gr.Textbox(label="确认新密码", type="password", value="")
        with gr.Row():
            confirm_pwd_btn = gr.Button("确认修改", variant="primary", size="sm")
            back_from_pwd_btn = gr.Button("返回登录", size="sm")
        pwd_msg = gr.HTML("")

    # ===================== 聊天主界面 =====================
    with gr.Column(visible=True) as chat_main_page:
        with gr.Row(elem_classes=["top-bar"]):
            logged_in_display = gr.Markdown("### 👤 已登录")
            change_pwd_btn = gr.Button("🔒 修改密码", size="sm", scale=0, min_width=100)
            logout_btn = gr.Button("🚪 退出", size="sm", scale=0, min_width=80)

        with gr.Row():
            with gr.Column(scale=1, min_width=200):
                gr.Markdown("### 🆕 对话")
                new_btn = gr.Button("➕ 新建会话", variant="primary", size="sm")

                spot_pool_state = gr.State([])   # 全部景点 (label, name)
                spot_offset_state = gr.State(0)   # 景点换一批的轮转偏移
                food_pool_state = gr.State([])    # 全部美食 (label, name)
                food_offset_state = gr.State(0)   # 美食换一批的轮转偏移
                with gr.Accordion("🏯 推荐景点（勾选=必去）", open=True):
                    with gr.Row():
                        select_all_btn = gr.Button("✅ 全选", size="sm", scale=1, min_width=0)
                        clear_spots_btn = gr.Button("🧹 清空", size="sm", scale=1, min_width=0)
                        shuffle_spots_btn = gr.Button("🔄 换一批", size="sm", scale=1, min_width=0)
                    must_spots = gr.CheckboxGroup(
                        choices=[], value=[], label="勾选后必定排进行程",
                        info="选好目的地自动列出；「换一批」会保留已勾选、替换其余",
                    )
                with gr.Accordion("🍜 美食推荐（勾选=想吃）", open=False):
                    with gr.Row():
                        select_all_food_btn = gr.Button("✅ 全选", size="sm", scale=1, min_width=0)
                        clear_food_btn = gr.Button("🧹 清空", size="sm", scale=1, min_width=0)
                        shuffle_food_btn = gr.Button("🔄 换一批", size="sm", scale=1, min_width=0)
                    want_food = gr.CheckboxGroup(
                        choices=[], value=[], label="勾选后会写进美食推荐",
                        info="选好目的地自动列出；「换一批」会保留已勾选、替换其余",
                    )

                with gr.Accordion("📝 历史会话", open=False):
                    session_list = gr.Radio(choices=[], value=None, label="选择对话")

                with gr.Accordion("⚙️ 设置", open=False):
                    gr.Markdown("#### 👤 账户")
                    user_id = gr.Textbox(label="已登录用户", value=DEFAULT_USER_ID, interactive=False)
                    gr.Markdown("#### 🧠 mem0")
                    use_mem0 = gr.Checkbox(
                        label="启用长期记忆", value=True,
                        info="开启后会记住你跨会话的偏好（如常去城市、预算习惯），"
                             "并在回答时自动参考；关闭则仅使用当前对话内容。",
                    )
                    mem0_top_k = gr.Slider(
                        1, 20, 5, step=1, label="检索 TopK",
                        info="每次从长期记忆中检索的条数，越大参考越多但可能引入噪声。",
                    )
                    gr.Markdown("#### 📚 RAG")
                    use_rag = gr.Checkbox(
                        label="启用知识库", value=False,
                        info="开启后回答会优先参考你上传并构建的本地文档（向量库）；"
                             "未构建知识库时无效果。",
                    )
                    rag_top_k = gr.Slider(
                        1, 10, 3, step=1, label="检索 TopK",
                        info="每次从知识库中检索的文档片段数。",
                    )
                    with gr.Row():
                        btn_rag_cfg = gr.Button("📚 向量库配置", size="sm")

                with gr.Accordion("📜 执行日志", open=False):
                    log_text = gr.Textbox(lines=30, interactive=False, show_label=False, max_lines=50, autoscroll=False)

            with gr.Column(scale=4):
                # 功能切换：两个按钮横排，默认显示「生成旅游方案」
                with gr.Row():
                    mode_plan_btn = gr.Button("✈️ 生成旅游方案", variant="primary", size="sm")
                    mode_guide_btn = gr.Button("✍️ 种草文案", variant="secondary", size="sm")

                with gr.Column(visible=True) as plan_panel:
                    with gr.Row():
                        plan_origin = gr.Textbox(label="出发地 *", placeholder="必填，如：北京", scale=1)
                        plan_dest = gr.Dropdown(
                            choices=[], value=[], label="目的地 *（可多选，输入后回车）",
                            multiselect=True, allow_custom_value=True, scale=1,
                        )
                    # 挂载点：JS 在此创建原生日历(input type=date)，避免 gr.HTML 清洗掉 input
                    gr.HTML('<div id="daterange_mount" class="date-row"></div>')
                    # 隐藏框：由原生日历自动写入 "start to end"
                    plan_daterange = gr.Textbox(elem_id="plan_daterange", value="")
                    with gr.Row():
                        plan_people = gr.Number(label="人数", value=2, precision=0, minimum=1, scale=1)
                        plan_budget = gr.Dropdown(
                            ["经济", "舒适", "豪华"], value="舒适", label="预算档次", scale=1
                        )
                    plan_extra = gr.Textbox(
                        label="其他要求（选填）", lines=2,
                        placeholder="例如：带老人小孩、爱吃辣、想看夜景、避免太赶、偏好博物馆…",
                    )
                    plan_btn = gr.Button("🚀 生成规划", variant="primary")

                with gr.Column(visible=False) as guide_panel:
                    guide_dest = gr.Textbox(label="目的地", placeholder="如：成都")
                    guide_notes = gr.Textbox(
                        label="每日游玩记录 *", lines=6,
                        placeholder="按天写你实际去了哪、吃了啥，越具体越好，例如：\n"
                                    "第1天：宽窄巷子逛吃，三大炮、糖油果子超赞；晚上九眼桥看夜景\n"
                                    "第2天：大熊猫基地早上去人少；午饭马旺子川菜；下午人民公园喝盖碗茶\n"
                                    "第3天：都江堰一日游，离堆公园+南桥",
                    )
                    with gr.Row():
                        guide_style = gr.Dropdown(
                            ["小红书种草", "朋友圈精简", "微博", "公众号长文", "简洁清单"],
                            value="小红书种草", label="文案风格", scale=1,
                        )
                        guide_btn = gr.Button("✍️ 生成攻略文案", variant="primary", scale=1)
                    gr.Markdown("生成后在下方对话框显示，可直接复制；也能用「导出」存成 PDF/Markdown。")
                # Gradio 6.x：Chatbot 仅支持 messages 格式（list[{"role","content"}]），无需 type 参数
                chatbot = gr.Chatbot(height=440)
                with gr.Row():
                    msg_input = gr.Textbox(placeholder="输入你的问题...", scale=5)
                    send_btn = gr.Button("发送", variant="primary", size="sm", scale=0, min_width=70)
                    stop_btn = gr.Button("⏹ 停止", variant="stop", size="sm", scale=0, min_width=70, visible=False)
                with gr.Row():
                    export_pdf_btn = gr.Button("📄 导出PDF", size="sm", scale=0, min_width=110)
                    export_md_btn = gr.Button("📝 导出Markdown", size="sm", scale=0, min_width=130)
                download_file = gr.File(label="📥 点这里下载（生成后出现）", visible=False, interactive=False)
                export_status = gr.Markdown("")

    # ===================== RAG 配置页 =====================
    with gr.Column(visible=True) as rag_config_page:
        gr.Markdown("## 📚 RAG 知识库配置")
        with gr.Row():
            uploaded_files = gr.Files(
                file_types=[".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv", ".tsv",
                            ".txt", ".md", ".html", ".htm", ".json", ".py", ".js", ".ts"],
                label="1. 上传文档/文件")
        with gr.Row():
            chunk_size = gr.Slider(200, 2000, 500, label="分块大小")
            chunk_overlap = gr.Slider(0, 500, 50, label="分块重叠")
            rag_top_k_cfg = gr.Slider(1, 10, 3, step=1, label="检索TopK")
        gr.Markdown("### 🔥 提示词工程配置")
        system_prompt = gr.Textbox(
            label="系统提示词", lines=3,
            value="你是一个专业的AI旅游规划助手。你可以使用以下工具：\n- 🌤️ 天气预报\n- 🚄 火车票查询\n- ✈️ 航班报价\n- 🔀 高铁/飞机时刻表对比\n- 💸 最便宜机票比价\n- 🏨 酒店搜索\n- 🏷️ 最便宜酒店比价\n- 🏯 景点搜索\n- 🗺️ 地图服务\n- 💰 预算预估\n- 📋 一键规划\n- 📚 联网攻略搜索\n- 🕐 当前时间\n遇到需要实时数据时务必主动调用工具，不要凭空编造信息。做行程规划或用户问当地攻略/避坑/必去时，调用 search_travel_guide 联网搜索公开攻略并提炼要点融入规划（小红书等需登录的平台无法抓取，以公开攻略为准）。当用户需要在高铁和飞机之间做选择、或要求对比交通方式时，调用 compare_train_flight（飞机数据用国内聚合数据源）。查国内航班时刻票价用 get_flights_juhe。当用户想找最便宜机票/酒店时，优先调用跨源工具 find_best_flight / find_best_hotel（会并行查询多个数据源并横向找全局最低价，未配置的源自动忽略）。把结果整理成对比表，并明确标出全局最低价及其来源。\n若系统提示中提供了【该用户的长期记忆】，在规划时应将其中的偏好（常用出发地、预算档次、口味、出行人数等）作为默认值优先采用，除非用户本次明确另有指定；缺少关键信息（如出发地/天数）时先简短追问再规划。\n重要：工具调用由系统自动完成，你最终回复给用户的必须是自然语言的中文方案，绝不能输出 JSON、函数名或工具调用参数。\n做行程规划时，按天输出，每天必须包含：🌤️天气、📍当天地点顺序(酒店→景点A→B→…，含地址，保留工具返回的 ![](链接) 图片不要删)、🚇当天路线(对每一段移动如 酒店→景点A 都要写门到门走法：从X步行/骑行N分钟到○○地铁站→乘几号线到△△站→换乘→几号口出→步行N分钟到达，全程N分钟，票价¥X；优先调 transit_route 实查，近距离写步行/打车并估车费)、🍜美食(餐厅+人均)、🏨当晚酒店+价格、💰当天花费小计；并在最前给攻略要点与高铁/飞机对比（若建议高铁/动车，必须推荐具体车次如 G1234，含出发到达时间、座位档位与票价）、最后给总预算。无论行程几天都要把每一天逐天完整写出，每天都给全部要素；绝对禁止省略/占位写法（如『后续X天按相同格式展开』『其余N天自行安排』『第X-Y天略』），天数多也要一天一天全部写完。地铁线路/出口/票价缺数据时按地址与常识合理补充并标注（参考）。用中文回复，格式清晰易读。")
        rag_prompt_template = gr.Textbox(
            label="RAG 提示词模板", lines=3,
            value="请根据以下参考资料回答用户问题：\n参考资料：{context}\n用户问题：{question}")
        temperature = gr.Slider(0.0, 1.0, 0.1, step=0.05, label="温度 Temperature")
        build_btn = gr.Button("🔨 构建向量库", variant="primary")
        build_status = gr.Markdown("")
        gr.Markdown("---")
        gr.Markdown("### 🌐 联网导入优秀攻略（追加进知识库）")
        with gr.Row():
            ingest_city = gr.Textbox(label="目的地", placeholder="如：成都", scale=2)
            ingest_topn = gr.Slider(1, 10, 5, step=1, label="导入篇数", scale=1)
            ingest_btn = gr.Button("🌐 检索并导入", variant="primary", scale=1)
        ingest_status = gr.Markdown("")
        gr.Markdown("---")
        test_query = gr.Textbox(label="测试RAG检索")
        test_btn = gr.Button("测试检索")
        test_out = gr.Textbox(label="检索结果", lines=6)
        back_to_chat_btn = gr.Button("🔙 返回对话")

    # ===================== 初始隐藏 =====================
    def _init_hide_pages():
        return (gr.update(visible=False), gr.update(visible=False), gr.update(visible=False))

    demo.load(_init_hide_pages, outputs=[change_pwd_page, chat_main_page, rag_config_page])

    # ===================== 登录/注册事件 =====================
    def _switch_to_login():
        return ("login", gr.update(value="登 录"), gr.update(elem_classes=["tab-on"]), gr.update(elem_classes=[]),
                "", "", gr.update(visible=False), "")

    def _switch_to_register():
        return ("register", gr.update(value="注 册"), gr.update(elem_classes=[]), gr.update(elem_classes=["tab-on"]),
                "", "", gr.update(visible=True), "")

    to_login_btn.click(_switch_to_login,
                       outputs=[auth_mode, submit_btn, to_login_btn, to_register_btn,
                                auth_msg, auth_password, auth_password2, auth_username])
    to_register_btn.click(_switch_to_register,
                          outputs=[auth_mode, submit_btn, to_login_btn, to_register_btn,
                                   auth_msg, auth_password, auth_password2, auth_username])

    def _do_auth(mode, username, password, password2):
        try:
            username = (username or "").strip()
            if not username or not password:
                return (None,
                        gr.update(), gr.update(), gr.update(),
                        "❌ 请填写用户名和密码",
                        gr.update(), gr.update(), gr.update(), [], gr.update(), gr.update(),
                        "", "")
            if mode == "register":
                if password != password2:
                    return (None,
                            gr.update(), gr.update(), gr.update(),
                            "❌ 两次密码不一致",
                            gr.update(), gr.update(), gr.update(), [], gr.update(), gr.update(),
                            "", "")
                ok, msg = register_user(username, password)
                if not ok:
                    return (None,
                            gr.update(), gr.update(), gr.update(),
                            msg,
                            gr.update(), gr.update(), gr.update(), [], gr.update(), gr.update(),
                            "", "")
                return ("login",
                        gr.update(value="登 录"), gr.update(), gr.update(),
                        f"✅ {msg}，请登录",
                        gr.update(), gr.update(), gr.update(), [],
                        gr.update(elem_classes=["tab-on"]), gr.update(elem_classes=[]),
                        "", gr.update(visible=False))

            ok, msg = login_user(username, password)
            if not ok:
                return (None,
                        gr.update(), gr.update(), gr.update(),
                        msg,
                        gr.update(), gr.update(), gr.update(), [], gr.update(), gr.update(),
                        "", "")

            load_sessions_for_user(username)
            state = get_state()
            hist = state.sessions[state.current_sid]["history"] if state.current_sid and state.current_sid in state.sessions else []
            return (
                username,
                gr.update(visible=False), gr.update(visible=True), gr.update(visible=False),
                f"✅ 登录成功！欢迎 {username}",
                f"### 👤 已登录：**{username}**",
                username,
                gr.update(choices=get_session_options(), value=state.current_sid),
                hist,
                gr.update(), gr.update(),
                "", "",
            )
        except Exception as e:
            logger.error("认证异常", exc_info=True)
            return (None,
                    gr.update(), gr.update(), gr.update(),
                    f"❌ 登录异常：{e}",
                    gr.update(), gr.update(), gr.update(), [], gr.update(), gr.update(),
                    "", "")

    _auth_inputs = [auth_mode, auth_username, auth_password, auth_password2]
    _auth_outputs = [auth_mode, auth_page, chat_main_page, rag_config_page,
                     auth_msg, logged_in_display, user_id, session_list, chatbot,
                     to_login_btn, to_register_btn, auth_password, auth_password2]
    submit_btn.click(_do_auth, inputs=_auth_inputs, outputs=_auth_outputs)
    # 在用户名/密码框里按 Enter 直接登录（无需点按钮）
    auth_username.submit(_do_auth, inputs=_auth_inputs, outputs=_auth_outputs)
    auth_password.submit(_do_auth, inputs=_auth_inputs, outputs=_auth_outputs)
    auth_password2.submit(_do_auth, inputs=_auth_inputs, outputs=_auth_outputs)

    # ===================== 退出登录 =====================
    def _do_logout():
        save_sessions_to_disk()
        get_state().sessions.clear()
        return (
            gr.update(visible=True), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False),
            [], "", "### 👤 已退出", DEFAULT_USER_ID,
            "", "", "", "",
        )

    logout_btn.click(_do_logout,
                     outputs=[auth_page, chat_main_page, change_pwd_page, rag_config_page,
                              chatbot, log_text, logged_in_display, user_id,
                              auth_username, auth_password, auth_password2, auth_msg])

    # ===================== 修改密码 =====================
    def _open_pwd_from_main():
        state = get_state()
        uid = state.active_user_id
        logger.info("_open_pwd_from_main: active_user_id=%r", uid)
        return (gr.update(visible=False), gr.update(visible=False), gr.update(visible=True), gr.update(visible=False),
                uid, "", "", "", "")

    def _open_pwd_from_auth():
        return (gr.update(visible=False), gr.update(visible=False), gr.update(visible=True), gr.update(visible=False),
                "", "", "", "", "")

    def _back_to_login():
        return (gr.update(visible=True), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False),
                "", "", "", "", "")

    def _do_change_pwd(username, old_pw, new_pw, new_pw2):
        logger.info("_do_change_pwd: username=%r", username)
        if not username or not username.strip():
            return (gr.update(), gr.update(), gr.update(), gr.update(),
                    username, "", "", "", "❌ 请输入用户名")
        if new_pw != new_pw2:
            return (gr.update(), gr.update(), gr.update(), gr.update(),
                    username, "", "", "", "❌ 两次新密码不一致")
        ok, msg = change_password(username.strip(), old_pw, new_pw)
        if ok:
            save_sessions_to_disk()
            get_state().sessions.clear()
            return (gr.update(visible=True), gr.update(visible=False), gr.update(visible=False), gr.update(visible=False),
                    username, "", "", "", f"✅ {msg}，请重新登录")
        return (gr.update(), gr.update(), gr.update(), gr.update(),
                username, old_pw, "", "", msg)

    _pwd_outputs = [auth_page, chat_main_page, change_pwd_page, rag_config_page,
                    pwd_page_user, old_pwd, new_pwd, new_pwd2, pwd_msg]

    change_pwd_btn.click(_open_pwd_from_main, outputs=_pwd_outputs)
    forgot_pwd_btn.click(_open_pwd_from_auth, outputs=_pwd_outputs)
    back_from_pwd_btn.click(_back_to_login, outputs=_pwd_outputs)
    confirm_pwd_btn.click(_do_change_pwd, inputs=[pwd_page_user, old_pwd, new_pwd, new_pwd2], outputs=_pwd_outputs)

    # ===================== RAG 页面切换 =====================
    def _show_rag_page():
        return gr.update(visible=False), gr.update(visible=True)

    def _hide_rag_page():
        return gr.update(visible=True), gr.update(visible=False)

    btn_rag_cfg.click(_show_rag_page, outputs=[chat_main_page, rag_config_page])
    back_to_chat_btn.click(_hide_rag_page, outputs=[chat_main_page, rag_config_page])

    def _new_chat_ui():
        """UI 层包装：新建会话后自动选中新会话。"""
        options, empty_history = new_chat()
        return gr.update(choices=options, value=get_state().current_sid), empty_history

    new_btn.click(_new_chat_ui, outputs=[session_list, chatbot])
    session_list.change(switch_chat, inputs=session_list, outputs=chatbot)

    # ===================== 聊天（流式）+ 强制停止 =====================
    def _start_chat():
        # 进入发送态：隐藏“发送”、显示“停止”
        return gr.update(visible=False), gr.update(visible=True)

    def _finish_chat():
        return gr.update(visible=True), gr.update(visible=False)

    def _force_stop():
        # 置停止标记：Agent 在工具/轮次边界检测后立即中断；同时关闭在途 LLM 流
        get_state().stop_requested = True
        force_stop_llm()
        return gr.update(visible=True), gr.update(visible=False)

    def chat_send_stream(text, history, use_rag, rag_top_k, system_prompt, rag_prompt_template,
                         temperature, use_mem0, mem0_top_k, request: gr.Request | None = None):
        """
        流式发送：逐 token 更新 chatbot（三.1）、显示工具调用状态（六.3）。
        最外层 try/except 保证异常时也能给出反馈，事件链的 _finish_chat 始终恢复按钮（五.3）。
        """
        state = get_state()
        history = history or []
        if not text.strip():
            yield "", history, "", gr.update()
            return

        uid = request.username if request and request.username else (state.active_user_id or "")
        current_sid = state.current_sid or ""

        try:
            short_msgs = _history_to_messages(history, keep_last=50)

            long_mem = ""
            if use_mem0 and uid:
                long_mem = mem0_search_text(user_id=uid, query=text, top_k=int(mem0_top_k))

            rag_ctx = retrieve_context(text, int(rag_top_k)) if use_rag else ""
            final_prompt = (
                rag_prompt_template.format(context=rag_ctx, question=text)
                if (use_rag and rag_ctx) else text
            )

            final_sys = system_prompt
            if long_mem:
                final_sys += "\n\n【该用户的长期记忆（mem0检索结果，仅供参考）】\n" + long_mem

            msgs = (
                [{"role": "system", "content": final_sys}]
                + short_msgs
                + [{"role": "user", "content": final_prompt}]
            )

            # 立即把用户消息和一个空的助手气泡显示出来，清空输入框
            history = history + [
                {"role": "user", "content": text},
                {"role": "assistant", "content": "🤔 正在思考…"},
            ]
            yield "", history, "", gr.update()

            agent = (
                state.sessions[current_sid].get("agent")
                if current_sid and current_sid in state.sessions else None
            )
            if agent is None:
                history[-1]["content"] = "⚠️ 当前会话不可用，请新建会话后重试。"
                yield "", history, "无可用会话", gr.update()
                return

            final_answer, last_log = "", ""
            for display, log in agent.run_stream(msgs, temperature=float(temperature)):
                final_answer, last_log = display, log
                history[-1]["content"] = display
                yield "", history, log, gr.update()

            # 落库 + 生成标题 + 写入长期记忆
            history[-1]["content"] = final_answer
            if current_sid and current_sid in state.sessions:
                state.sessions[current_sid]["history"] = history
                cur_title = state.sessions[current_sid].get("title") or "新对话"
                if cur_title == "新对话":
                    state.sessions[current_sid]["title"] = _gen_session_title(text)

            if use_mem0 and uid and current_sid and final_answer:
                mem0_add_turn(user_id=uid, run_id=current_sid, user_text=text, assistant_text=final_answer)

            save_sessions_to_disk()
            yield "", history, last_log, gr.update(choices=get_session_options(), value=state.current_sid)

        except Exception as e:
            logger.error("聊天处理异常", exc_info=True)
            if history and history[-1].get("role") == "assistant":
                history[-1]["content"] = f"⏹ 请求失败：{e}"
            yield "", history, f"⏹ 请求失败：{e}", gr.update()

    def _parse_date(d):
        """把日期字符串解析成 date（取前 10 位 YYYY-MM-DD）。失败返回 None。"""
        if not d:
            return None
        try:
            return datetime.strptime(str(d)[:10], "%Y-%m-%d").date()
        except (TypeError, ValueError):
            return None

    def _parse_range(s):
        """解析 flatpickr 日期范围字符串 '2026-07-10 to 2026-07-13' → (起, 止)。"""
        parts = re.split(r"\s*(?:to|至|~|—|－|－)\s*", (s or "").strip())
        parts = [p for p in parts if p.strip()]
        if not parts:
            return None, None
        sd = _parse_date(parts[0])
        ed = _parse_date(parts[1]) if len(parts) >= 2 else sd
        return sd, ed

    def plan_send_stream(origin, dest, daterange, people, budget, extra, must, foods, history,
                         use_rag, rag_top_k, system_prompt, rag_prompt_template,
                         temperature, use_mem0, mem0_top_k, request: gr.Request | None = None):
        """一键规划：校验必填项 → 解析日期范围算天数 → 拼成规划 prompt（含多目的地/必去景点/其他要求）。"""
        history = history or []
        origin = (origin or "").strip()
        # 目的地可多选：dest 为列表（多选下拉）或字符串
        if isinstance(dest, (list, tuple)):
            dests = [str(d).strip() for d in dest if str(d).strip()]
        else:
            dests = [x.strip() for x in re.split(r"[,，、]", str(dest or "")) if x.strip()]
        sd, ed = _parse_range(daterange)
        missing = []
        if not origin:
            missing.append("出发地")
        if not dests:
            missing.append("目的地")
        if not sd or not ed:
            missing.append("出行日期")
        if missing:
            history = history + [
                {"role": "assistant", "content": "⚠️ 请填写必填项：" + "、".join(missing)}
            ]
            yield "", history, "缺少必填项：" + "、".join(missing), gr.update()
            return
        if ed < sd:
            history = history + [
                {"role": "assistant", "content": "⚠️ 结束日期不能早于出发日期，请重新选择。"}
            ]
            yield "", history, "日期区间不合法", gr.update()
            return

        # 自动把目的地的优秀攻略案例导入知识库（每个城市每进程只导一次，避免重复抓取）
        new_cities = [c for c in dests if c not in _auto_ingested]
        if new_cities:
            yield "", history + [
                {"role": "assistant", "content": "📚 正在收集优秀攻略案例并加入知识库…"}
            ], "正在导入攻略…", gr.update()
            for c in new_cities:
                try:
                    ingest_travel_cases(c, top_n=2)
                except Exception:
                    logger.debug("自动导入攻略失败：%s", c, exc_info=True)
                _auto_ingested.add(c)

        days_i = (ed - sd).days + 1  # 含首尾两天
        nights = max(0, days_i - 1)
        date_str = sd.isoformat()
        city_count = len(dests)
        dest_str = "、".join(dests)
        people_i = max(1, int(people) if people else 1)
        budget_map = {"经济": "economy", "舒适": "mid", "豪华": "comfort"}
        budget_level = budget_map.get(budget, "mid")
        must_list = [m for m in (must or []) if m]
        must_str = ",".join(must_list)
        must_part = (
            f"用户已勾选必去景点：{('、'.join(must_list))}，必须排进相应城市的行程，调用时传入 must_have。"
            if must_list else ""
        )
        food_list = [f for f in (foods or []) if f]
        food_part = f"用户想吃的美食/餐厅：{('、'.join(food_list))}，请安排进美食推荐。" if food_list else ""
        extra_part = f"其他要求：{extra.strip()}。" if (extra and extra.strip()) else ""
        multi_part = (
            f"多个目的地请分城市规划，并补充城市间的衔接交通。"
            if city_count > 1 else ""
        )
        text = (
            f"帮我规划一次旅行：从 {origin} 到 {dest_str}，{date_str} 出发，"
            f"{days_i} 天 {nights} 晚，{people_i} 人，预算{budget}。"
            f"{must_part}{food_part}{extra_part}{multi_part}"
            "请先用旅行规划工具(plan_trip_overview 等)查实时数据，再整理成中文行程方案。\n"
            "【格式要求·必须严格遵守】先给『网络攻略要点』和『高铁/飞机交通对比』"
            "（**若建议坐高铁/动车，必须明确推荐具体车次，如 G1234，并给出发到达时间、座位档位与票价**），"
            "然后逐天输出，每一天都必须包含以下全部要素：\n"
            "1. 🌤️ 当天天气（温度/天气/是否带伞）\n"
            "2. 📍 当天地点顺序：把当天要去的点按顺序列出（酒店→景点A→景点B→…→酒店），"
            "每个景点给名称+地址，并保留工具返回的景点图片（形如 ![名称](链接) 原样保留，不要删）\n"
            "3. 🚇 当天路线（逐段写，最重要）：对每一段移动（如 酒店A→景点B），都要写清**门到门**的走法——"
            "先优先调用 transit_route 工具查实时公交/地铁，再按这个模板写：\n"
            "   『从X出发 → 步行/骑行约N分钟到○○地铁站 → 乘地铁几号线 坐到△△站 →（如需换乘：换几号线坐到□□站）→ 从几号口出 → 步行N分钟到目的地，全程约N分钟，票价¥X』\n"
            "   每段都要有：起点、到地铁口的接驳方式与时长、地铁线路与上下车站、换乘、出口、出站后步行、总时长、票价；近距离可写步行/打车并给预估车费\n"
            "4. 🍜 美食：推荐餐厅 + 人均价格\n"
            "5. 🏨 当晚住宿：酒店名 + 每晚价格\n"
            "6. 💰 当天花费小计（交通+门票+餐饮+住宿）\n"
            "最后给出『总预算』。地铁线路/出口/票价若工具未提供，请依据景点地址中的地铁信息和你的常识合理给出，并标注（参考）。\n"
            f"⚠️必须把全部 {days_i} 天逐天完整写出（第1天到第{days_i}天每一天都要有完整内容）。"
            "**绝对禁止任何省略/占位写法**，例如『后续X天行程按相同格式展开』『其余N天自行安排』"
            "『第X-Y天略』『同上』等都不允许；哪怕天数多，也要老老实实一天一天全部写完。\n"
            "用自然语言 + Markdown 清晰排版；不要输出 JSON、函数名或工具参数。"
        )
        # 先确定性收集目的地景点配图（不依赖模型是否调用工具/是否保留图片）
        photo_items, seen_ph = [], set()
        for c in dests:
            for name, url in recommend_spot_photos(c, 8):
                if name not in seen_ph:
                    seen_ph.add(name)
                    photo_items.append(f"![{name}]({url})")
            if len(photo_items) >= 8:
                break
        photo_md = ("\n\n### 📷 景点配图\n" + "\n".join(photo_items[:8])) if photo_items else ""

        # 注意：不强制开启 RAG（强制 RAG 会让模型只读"参考资料"而不调用 plan_trip_overview，丢失图片）。
        last = None
        for tup in chat_send_stream(
            text, history, use_rag, rag_top_k, system_prompt, rag_prompt_template,
            temperature, use_mem0, mem0_top_k, request,
        ):
            last = tup
            yield tup
        # 流式结束后：补全被省略的天数 + 补景点配图 + 外链图片内嵌成 base64
        if last:
            _msg, hist, log, sess = last
            if hist and hist[-1].get("role") == "assistant":
                content = hist[-1].get("content") or ""
                content = _complete_missing_days(content, days_i)  # 模型偷懒省略时自动补全
                if photo_md and "景点配图" not in content:
                    content += photo_md
                content = _embed_images_data_uri(content)
                hist[-1]["content"] = content
                try:
                    save_sessions_to_disk()
                except Exception:
                    pass
                yield "", hist, log, sess

    # ===================== 旅游攻略/种草文案生成 =====================
    _GUIDE_SYS = (
        "你是资深旅行博主和种草文案写手。根据用户提供的『每日真实游玩记录』，写一篇可直接复制发布的旅游攻略文案。要求：\n"
        "1) 一个吸睛标题（含 emoji 和钩子/数字，如『成都3天2夜｜本地人私藏的宝藏路线✨』）；\n"
        "2) 开头一两句抓人的引入；\n"
        "3) 按天展开(Day1/Day2…)，把用户写的小众景点、特色小吃写得有画面感、有体验和情绪，适当加 emoji、短句、分点；\n"
        "4) 用户提到的交通/花费/避雷/最佳时间，整理成实用 tips；没提到就不要编造具体数字；\n"
        "5) 结尾一句引导互动（点赞收藏关注）；\n"
        "6) 末尾给 8-12 个相关话题标签 #xxx。\n"
        "只输出可直接发布的文案本身，不要任何解释或前后缀，不要输出 JSON。用中文。"
    )

    def guide_send_stream(dest, notes, style, history,
                          use_rag, rag_top_k, system_prompt, rag_prompt_template,
                          temperature, use_mem0, mem0_top_k, request: gr.Request | None = None):
        """根据用户每日游玩记录，生成可直接发布的攻略文案（复用聊天流式管线，用文案写手 system）。"""
        history = history or []
        notes = (notes or "").strip()
        if not notes:
            history = history + [{"role": "assistant", "content": "⚠️ 请先填写『每日游玩记录』。"}]
            yield "", history, "缺少游玩记录", gr.update()
            return
        text = (
            f"目的地：{(dest or '').strip() or '（见记录）'}。文案风格：{style}。\n"
            f"我的每日游玩记录如下，请据此生成一篇可直接发布的攻略文案：\n{notes}"
        )
        # 用文案写手 system，不开知识库/工具，避免跑去查数据
        yield from chat_send_stream(
            text, history, False, rag_top_k, _GUIDE_SYS, rag_prompt_template,
            max(float(temperature or 0.1), 0.7), use_mem0, mem0_top_k, request,
        )

    _ci = [msg_input, chatbot, use_rag, rag_top_k, system_prompt, rag_prompt_template, temperature, use_mem0, mem0_top_k]
    _co = [msg_input, chatbot, log_text, session_list]
    _plan_inputs = [plan_origin, plan_dest, plan_daterange, plan_people, plan_budget, plan_extra,
                    must_spots, want_food, chatbot, use_rag, rag_top_k, system_prompt,
                    rag_prompt_template, temperature, use_mem0, mem0_top_k]
    _guide_inputs = [guide_dest, guide_notes, guide_style, chatbot, use_rag, rag_top_k,
                     system_prompt, rag_prompt_template, temperature, use_mem0, mem0_top_k]

    _SPOT_BATCH = 18  # 景点每批展示数

    def _collect(dest, fetch, top_n):
        """按目的地（可多选）聚合推荐项 → (label, name) 列表。
        多地点时**按星级全局排序**（高分的不分城市直接排前），而非一个城市排完再排下一个。"""
        cities = dest if isinstance(dest, (list, tuple)) else [dest]
        cities = [str(c).strip() for c in cities if str(c).strip()]
        multi = len(cities) > 1
        items, seen = [], set()
        for c in cities:
            for label, name in fetch(c, top_n):
                if name in seen:
                    continue
                seen.add(name)
                # 从 label 里解析星级（形如 "名称  ⭐4.8"）用于全局排序
                m = re.search(r"⭐\s*([\d.]+)", label)
                rating = float(m.group(1)) if m else 0.0
                disp = f"{c}·{name}  ⭐{rating}" if (multi and rating) else (f"{c}·{name}" if multi else label)
                items.append((rating, disp, name))
        # 按星级降序全局排序
        items.sort(key=lambda x: x[0], reverse=True)
        return [(disp, name) for _, disp, name in items]

    # 选好目的地（可多选）→ 自动列出各城市「推荐景点 + 美食」到左侧
    def _auto_list(dest):
        spot_pool = _collect(dest, recommend_spot_choices, 40)   # 全部景点候选
        food_pool = _collect(dest, recommend_food_choices, 30)   # 全部美食候选
        return (
            gr.update(choices=spot_pool[:_SPOT_BATCH], value=[],
                      label="勾选=必去" if spot_pool else "未找到推荐景点（确认目的地）"),
            spot_pool, 0,
            gr.update(choices=food_pool[:_SPOT_BATCH], value=[],
                      label="勾选=想吃" if food_pool else "未找到美食推荐（确认目的地）"),
            food_pool, 0,
        )

    plan_dest.change(
        _auto_list, inputs=[plan_dest],
        outputs=[must_spots, spot_pool_state, spot_offset_state,
                 want_food, food_pool_state, food_offset_state],
    )

    # 换一批：保留已勾选，其余按轮转窗口换下一批（窗口始终取 min(批量,剩余) 个，不漏不重）
    def _shuffle(pool, offset, selected):
        pool = pool or []
        selected = set(selected or [])
        sel_items = [(l, n) for (l, n) in pool if n in selected]
        rest = [(l, n) for (l, n) in pool if n not in selected]
        if not rest:
            return gr.update(value=list(selected)), offset
        new_off = (offset + _SPOT_BATCH) % len(rest)
        k = min(_SPOT_BATCH, len(rest))
        window = [rest[(new_off + i) % len(rest)] for i in range(k)]
        return gr.update(choices=sel_items + window, value=list(selected)), new_off

    shuffle_spots_btn.click(
        _shuffle, inputs=[spot_pool_state, spot_offset_state, must_spots],
        outputs=[must_spots, spot_offset_state],
    )
    shuffle_food_btn.click(
        _shuffle, inputs=[food_pool_state, food_offset_state, want_food],
        outputs=[want_food, food_offset_state],
    )

    # 全选（列出全部并勾选）/ 清空 —— 景点 & 美食对称
    select_all_btn.click(lambda pool: gr.update(choices=pool or [], value=[n for _, n in (pool or [])]),
                         inputs=[spot_pool_state], outputs=[must_spots])
    clear_spots_btn.click(lambda: gr.update(value=[]), outputs=[must_spots])
    select_all_food_btn.click(lambda pool: gr.update(choices=pool or [], value=[n for _, n in (pool or [])]),
                              inputs=[food_pool_state], outputs=[want_food])
    clear_food_btn.click(lambda: gr.update(value=[]), outputs=[want_food])

    # ===== 导出 PDF/Markdown：本地应用——生成后直接打开文件 + 提供下载链接（双保险） =====
    # 浏览器下载按钮在本环境不灵；因 app 跑在本机，直接用 os.startfile 打开生成的文件最可靠。
    def _export_file(history, fmt, request: gr.Request | None = None):
        user = request.username if request and request.username else (get_state().active_user_id or "user")
        if not history:
            return gr.update(visible=False), "⚠️ 还没有可导出的内容，请先生成一次方案。"
        try:
            path = export_plan_pdf(history, user) if fmt == "pdf" else export_plan_markdown(history, user)
            opened = False
            try:
                os.startfile(path)  # 本机直接用默认程序打开(PDF阅读器/记事本)
                opened = True
            except Exception:
                logger.debug("os.startfile 打开失败，回退到下载链接", exc_info=True)
            tip = "✅ 已生成并自动打开" if opened else "✅ 已生成"
            return gr.update(value=path, visible=True), f"{tip}：{path}\n（如未自动打开，点上方「📥 下载」，或到该路径查看）"
        except ValueError as e:
            return gr.update(visible=False), f"⚠️ {e}"
        except Exception as e:
            logger.warning("导出失败: %s", fmt, exc_info=True)
            return gr.update(visible=False), f"❌ 导出失败：{e}"

    def _export_pdf(history, request: gr.Request | None = None):
        return _export_file(history, "pdf", request)

    def _export_md(history, request: gr.Request | None = None):
        return _export_file(history, "md", request)

    export_pdf_btn.click(_export_pdf, inputs=[chatbot], outputs=[download_file, export_status])
    export_md_btn.click(_export_md, inputs=[chatbot], outputs=[download_file, export_status])

    _send_evt = send_btn.click(_start_chat, outputs=[send_btn, stop_btn]).then(
        chat_send_stream, inputs=_ci, outputs=_co)
    _send_evt.then(_finish_chat, outputs=[send_btn, stop_btn])

    _submit_evt = msg_input.submit(_start_chat, outputs=[send_btn, stop_btn]).then(
        chat_send_stream, inputs=_ci, outputs=_co)
    _submit_evt.then(_finish_chat, outputs=[send_btn, stop_btn])

    _plan_evt = plan_btn.click(_start_chat, outputs=[send_btn, stop_btn]).then(
        plan_send_stream, inputs=_plan_inputs, outputs=_co)
    _plan_evt.then(_finish_chat, outputs=[send_btn, stop_btn])

    _guide_evt = guide_btn.click(_start_chat, outputs=[send_btn, stop_btn]).then(
        guide_send_stream, inputs=_guide_inputs, outputs=_co)
    _guide_evt.then(_finish_chat, outputs=[send_btn, stop_btn])

    # 功能切换：旅游方案 / 种草文案（同时只显示一个面板，并高亮当前按钮）
    mode_plan_btn.click(
        lambda: (gr.update(visible=True), gr.update(visible=False),
                 gr.update(variant="primary"), gr.update(variant="secondary")),
        outputs=[plan_panel, guide_panel, mode_plan_btn, mode_guide_btn],
    )
    mode_guide_btn.click(
        lambda: (gr.update(visible=False), gr.update(visible=True),
                 gr.update(variant="secondary"), gr.update(variant="primary")),
        outputs=[plan_panel, guide_panel, mode_plan_btn, mode_guide_btn],
    )

    # 停止：中断在途流式请求并取消生成器，同时恢复按钮状态
    stop_btn.click(
        _force_stop,
        outputs=[send_btn, stop_btn],
        cancels=[_send_evt, _submit_evt, _plan_evt, _guide_evt],
    )

    build_btn.click(build_faiss_db, inputs=[uploaded_files, chunk_size, chunk_overlap], outputs=build_status)
    test_btn.click(retrieve_context, inputs=[test_query, rag_top_k_cfg], outputs=test_out)

    def _ingest(city, topn):
        if not (city or "").strip():
            return "⚠️ 请填写目的地。"
        try:
            return ingest_travel_cases(city, int(topn))
        except Exception as e:
            logger.warning("联网导入攻略失败", exc_info=True)
            return f"❌ 导入失败：{e}"

    ingest_btn.click(_ingest, inputs=[ingest_city, ingest_topn], outputs=ingest_status)


def main():
    """入口函数。"""
    # 双保险：环境变量级别关闭 Gradio 遥测（部分版本在 import 阶段即读取）
    os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    validate_config()
    init_session()
    save_sessions_to_disk()
    logger.info("=" * 40)
    logger.info("AI旅游规划助手 启动中...")
    logger.info("已注册工具数: %d", len(mcp.get_tool_definitions()))
    logger.info("=" * 40)
    # Gradio 6.x：
    # - head：自定义 <head>（CSS/JS）注入
    # - ssr_mode=False：关闭 Node 服务端渲染，消除首次交互的 SSR 预热延迟（点击长时间转圈的主因）
    # - show_error=True：后端异常直接显示在界面，便于排查
    demo.launch(
        server_name="0.0.0.0",
        server_port=7860,
        head=HEAD,
        ssr_mode=False,
        show_error=True,
        allowed_paths=[str(EXPORT_DIR)],  # 允许前端下载导出目录里的 PDF/MD
    )


if __name__ == "__main__":
    main()
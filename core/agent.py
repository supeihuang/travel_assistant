"""
Agent — LLM + 工具调用循环
优化：
— run_stream 生成器：逐 token 流式产出最终答案 + 工具调用状态（三.1 / 六.3）
— 对话历史自动摘要：超长时压缩早期对话，保留最近若干轮（四.1）
— run_with_log 保留同步接口，向后兼容
"""
import json
import logging
import re
from typing import Dict, Iterator, List, Tuple

from travel_assistant.core.app_state import get_state
from travel_assistant.core.llm_client import QwenLLM, llm
from travel_assistant.tools.registry import MCPToolManager, mcp

logger = logging.getLogger(__name__)


def _looks_like_json(text: str) -> bool:
    """粗判最终答案是否是 JSON / 函数调用参数转储（而非给用户看的中文方案）。"""
    s = (text or "").strip()
    if not s:
        return False
    # 去掉 ```json ... ``` 代码块围栏再判断
    if s.startswith("```"):
        s = s.strip("`")
        s = s[4:].strip() if s.lower().startswith("json") else s.strip()
    if s[:1] in ("{", "[") and s[-1:] in ("}", "]") and '"' in s and ":" in s:
        return True
    # 命中函数名/典型参数键，且基本没有中文行文，视为参数转储
    markers = ("plan_trip_overview", '"from_city"', '"city"', '"must_have"', '"budget_level"',
               "from_city=", "budget_level=", "tool_call", "function")
    if any(m in s for m in markers):
        chinese = sum("一" <= ch <= "鿿" for ch in s)
        if chinese < 10:
            return True
    return False


_DAY_PH_RE = re.compile(
    r"[（(][^）)]*?(?:后续|其余|剩余|接下来|余下|以下|后面)[^）)]*?(\d+)?\s*天[^）)]*?[）)]"
)


def _complete_omitted_days(content: str, llm_client) -> str:
    """检测“（后续X天按相同格式展开…）”等省略占位，调用 LLM 把被省略的天数按相同格式补全。
    覆盖表单和自由聊天所有规划路径。最多补 3 轮，避免死循环。"""
    if not content or not _DAY_PH_RE.search(content):
        return content
    for _ in range(3):
        m = _DAY_PH_RE.search(content)
        if not m:
            break
        remain = int(m.group(1)) if m.group(1) else 0
        content = (content[:m.start()].rstrip() + "\n" + content[m.end():].lstrip()).strip()
        nums = [int(n) for n in re.findall(r"第\s*(\d+)\s*天", content)]
        maxday = max(nums) if nums else 0
        total = (maxday + remain) if remain else (maxday + 1)
        start = maxday + 1
        if start > total:
            break
        try:
            resp = llm_client.chat(
                [
                    {"role": "system", "content": "你是旅游规划助手，只输出行程正文，禁止任何省略或占位。"},
                    {"role": "user", "content":
                        f"已写好的行程如下：\n{content[-3500:]}\n\n"
                        f"请用**完全相同的详细格式**接着写出第{start}天到第{total}天，"
                        "每天含：🌤️天气、📍当天地点+地址、🚇门到门交通(几号线/上下车站/几号口/步行/票价)、"
                        "🍜美食(餐厅+人均)、🏨当晚酒店+价格、💰当天小计。"
                        "只输出新增这几天，不要重复前文、不要省略、不要占位、不要解释。"},
                ],
                temperature=0.4,
            )
            more = (resp["choices"][0]["message"].get("content") or "").strip()
        except Exception:
            logger.warning("补全省略天数失败", exc_info=True)
            more = ""
        if not more:
            break
        content = content.rstrip() + "\n\n" + more
    return content


# 历史摘要触发阈值：保留最近 KEEP_RECENT_TURNS 轮完整对话，
# 当全部对话字符数超过 SUMMARY_TRIGGER_CHARS 时，对更早的对话做摘要。
KEEP_RECENT_TURNS = 5
SUMMARY_TRIGGER_CHARS = 8000


class Agent:
    """LLM Agent：自动判断何时调用工具，直到模型返回最终答案。"""

    def __init__(self, llm_client: QwenLLM = llm, tool_mgr: MCPToolManager = mcp):
        self.llm = llm_client
        self.tools = tool_mgr

    # ====================== 历史摘要（四.1） ======================
    def _summarize_history(self, older: List[Dict]) -> str:
        """将较早的对话压缩为简短摘要（额外一次小调用）。失败返回空串。"""
        try:
            transcript = "\n".join(
                f"{m.get('role')}: {str(m.get('content') or '')[:500]}" for m in older
            )
            resp = self.llm.chat(
                [
                    {
                        "role": "system",
                        "content": "你是对话摘要助手。用简洁中文概括以下对话中的关键事实、"
                        "用户偏好与已确定的信息，保留地名/日期/预算等要点，不超过200字。",
                    },
                    {"role": "user", "content": transcript},
                ],
                temperature=0.1,
            )
            return resp["choices"][0]["message"].get("content", "").strip()
        except Exception:
            logger.warning("历史摘要生成失败，跳过摘要", exc_info=True)
            return ""

    def _maybe_summarize(self, messages: List[Dict]) -> List[Dict]:
        """超长对话自动摘要：system + 摘要 + 最近若干轮。"""
        system_msgs = [m for m in messages if m.get("role") == "system"]
        convo = [m for m in messages if m.get("role") in ("user", "assistant")]
        if len(convo) <= KEEP_RECENT_TURNS * 2:
            return messages
        total_chars = sum(len(str(m.get("content") or "")) for m in convo)
        if total_chars < SUMMARY_TRIGGER_CHARS:
            return messages

        recent = convo[-KEEP_RECENT_TURNS * 2:]
        older = convo[: -KEEP_RECENT_TURNS * 2]
        summary = self._summarize_history(older)
        if not summary:
            return messages

        base_sys = system_msgs[0]["content"] if system_msgs else ""
        new_system = {
            "role": "system",
            "content": base_sys + "\n\n【更早对话的摘要（自动生成，仅供参考）】\n" + summary,
        }
        logger.info("对话历史已摘要：压缩 %d 条早期消息", len(older))
        return [new_system] + recent

    # ====================== 同步接口（向后兼容） ======================
    def run_with_log(
        self,
        messages: List[Dict],
        temperature: float = 0.1,
        max_tool_loops: int = 4,
    ) -> Tuple[str, str]:
        """执行对话并返回 (答案, 执行日志)。"""
        messages = self._maybe_summarize(messages)
        log_parts = ["=" * 50]
        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        log_parts.append(f"[1] 用户提问：{last_user}")
        log_parts.append("[2] 访问大模型，决策是否调用工具")

        resp = self.llm.chat(messages, self.tools.get_tool_definitions(), temperature=temperature)
        choice = resp["choices"][0]
        messages.append(choice["message"])

        loops = 0
        while choice.get("finish_reason") == "tool_calls":
            loops += 1
            if loops > max_tool_loops:
                log_parts.append("[3] 工具调用次数过多，已中断")
                messages.append(
                    {
                        "role": "assistant",
                        "content": "工具调用次数过多，已中断。请换一种问法重试。",
                    }
                )
                break

            tool_calls = choice["message"]["tool_calls"]
            log_parts.append(f"[3] 触发 Function Call，共 {len(tool_calls)} 个调用")

            for tc in tool_calls:
                name = tc["function"]["name"]
                try:
                    args = json.loads(tc["function"]["arguments"])
                except Exception:
                    args = {}
                    logger.debug("工具参数 JSON 解析失败，回退为空 dict: %s", name)

                log_parts.append(f"  调用工具：{name}，入参：{args}")
                res = self.tools.call_tool(name, args)
                log_parts.append(f"  工具执行返回：{res}")
                messages.append(
                    {"role": "tool", "tool_call_id": tc["id"], "content": res}
                )

            log_parts.append("[4] 回传工具结果至大模型")
            resp = self.llm.chat(
                messages, self.tools.get_tool_definitions(), temperature=temperature
            )
            choice = resp["choices"][0]
            messages.append(choice["message"])

        ans = choice["message"].get("content", "")
        log_parts.append(f"[5] 输出答案\n[6] {ans}\n" + "=" * 50)
        logger.debug("Agent 完成，共 %d 轮工具调用", loops)
        return ans, "\n".join(log_parts)

    # ====================== 流式接口（三.1） ======================
    def run_stream(
        self,
        messages: List[Dict],
        temperature: float = 0.1,
        max_tool_loops: int = 4,
    ) -> Iterator[Tuple[str, str]]:
        """
        流式执行对话，逐步产出 (当前可显示文本, 执行日志)。
        — 工具调用阶段：可显示文本为状态提示（如“🔧 正在调用 …”）。
        — 最终回答阶段：逐 token 增量产出答案。
        """
        messages = self._maybe_summarize(messages)
        log_parts = ["=" * 50]
        last_user = next(
            (m["content"] for m in reversed(messages) if m.get("role") == "user"),
            "",
        )
        log_parts.append(f"[1] 用户提问：{last_user}")
        log_parts.append("[2] 访问大模型，决策是否调用工具")
        yield "🤔 正在思考…", "\n".join(log_parts)

        state = get_state()
        state.stop_requested = False  # 新一轮生成开始，清除上次的停止标记

        loops = 0
        reformat_tries = 0
        tool_defs = self.tools.get_tool_definitions()

        while True:
            if state.stop_requested:
                log_parts.append("[!] 用户已停止生成")
                yield "⏹ 已停止生成。", "\n".join(log_parts)
                return
            content_acc = ""
            tool_slots: Dict[int, Dict] = {}
            finish_reason = None

            for choice in self.llm.chat_stream(messages, tool_defs, temperature=temperature):
                delta = choice.get("delta") or {}
                piece = delta.get("content")
                if piece:
                    content_acc += piece
                    yield content_acc, "\n".join(log_parts)
                for tc in (delta.get("tool_calls") or []):
                    idx = tc.get("index", 0)
                    slot = tool_slots.setdefault(
                        idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                    )
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += fn["arguments"]
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]

            if finish_reason == "tool_calls" and tool_slots:
                loops += 1
                if loops > max_tool_loops:
                    log_parts.append("[3] 工具调用次数过多，已中断")
                    yield "工具调用次数过多，已中断。请换一种问法重试。", "\n".join(log_parts)
                    return

                tool_calls = [tool_slots[i] for i in sorted(tool_slots)]
                messages.append(
                    {"role": "assistant", "content": content_acc or None, "tool_calls": tool_calls}
                )
                names = "、".join(tc["function"]["name"] for tc in tool_calls)
                log_parts.append(f"[3] 触发 Function Call，共 {len(tool_calls)} 个调用：{names}")
                yield f"🔧 正在调用工具：{names} …", "\n".join(log_parts)

                for tc in tool_calls:
                    if state.stop_requested:
                        log_parts.append("[!] 用户已停止生成（工具执行中断）")
                        yield "⏹ 已停止生成。", "\n".join(log_parts)
                        return
                    name = tc["function"]["name"]
                    try:
                        args = json.loads(tc["function"]["arguments"] or "{}")
                    except Exception:
                        args = {}
                        logger.debug("工具参数 JSON 解析失败，回退为空 dict: %s", name)
                    log_parts.append(f"  调用工具：{name}，入参：{args}")
                    res = self.tools.call_tool(name, args)
                    log_parts.append(f"  工具执行返回：{res}")
                    messages.append({"role": "tool", "tool_call_id": tc["id"], "content": res})

                log_parts.append("[4] 回传工具结果至大模型，整理答案…")
                yield "📝 正在整理答案 …", "\n".join(log_parts)
                continue

            # 兜底：若最终答案疑似 JSON/参数转储，自动追加一轮整理为中文方案（最多 1 次）
            if _looks_like_json(content_acc) and reformat_tries < 1:
                reformat_tries += 1
                messages.append({"role": "assistant", "content": content_acc})
                messages.append({
                    "role": "user",
                    "content": "上面是工具返回或中间数据，请把它整理成给我看的中文行程方案，"
                               "用 Markdown 排版清晰呈现，不要输出任何 JSON、函数名或参数。",
                })
                log_parts.append("[*] 检测到疑似 JSON 输出，自动追加一轮整理为中文方案")
                yield "📝 正在整理为中文方案 …", "\n".join(log_parts)
                continue

            # 兜底：检测“后续X天按相同格式展开”等省略占位，自动补全被省略的天数（覆盖表单+自由聊天）
            content_acc = _complete_omitted_days(content_acc, self.llm)

            # 兜底配图：模型常会丢弃工具返回的景点图片 markdown，这里把缺失的图片补回最终答案
            tool_imgs = []
            for m in messages:
                if m.get("role") == "tool":
                    tool_imgs += re.findall(r"!\[[^\]]*\]\(https?://[^)]+\)", str(m.get("content") or ""))
            missing = [i for i in dict.fromkeys(tool_imgs) if i not in content_acc]
            if missing:
                content_acc += "\n\n### 📷 景点配图\n" + "\n".join(missing[:15])
                yield content_acc, "\n".join(log_parts)

            # 最终答案
            messages.append({"role": "assistant", "content": content_acc})
            log_parts.append(f"[5] 输出答案\n[6] {content_acc}\n" + "=" * 50)
            logger.debug("Agent(流式) 完成，共 %d 轮工具调用", loops)
            yield content_acc, "\n".join(log_parts)
            return

"""
对话/规划结果导出工具
— 导出为 Markdown（保留 emoji）
— 导出为 PDF（reportlab + 内置中文字体 STSong-Light，无需外部字体文件）

供 UI 的「导出」按钮调用；不是 LLM 工具，不注册到 mcp。
"""
import base64
import logging
import os
import re
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import List

import requests

from travel_assistant.config import CACHE_DIR

logger = logging.getLogger(__name__)

EXPORT_DIR = Path(CACHE_DIR).parent / "exports"


def _safe_name(s: str) -> str:
    # 仅保留 ASCII 字母数字（中文文件名会导致部分前端下载链接失效），非 ASCII 一律转下划线
    name = re.sub(r"[^A-Za-z0-9_-]", "_", (s or "user")).strip("_")
    return name[:32] or "user"


_PLAN_MARKERS = ("规划", "行程", "预算", "按天", "景点", "Day", "第 1 天", "第1天")


def _msg_text(m) -> str:
    content = m.get("content") if isinstance(m, dict) else None
    if isinstance(content, list):
        content = "".join(
            (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
        )
    return str(content or "").strip()


def _last_plan_text(history: List[dict]) -> str:
    """优先取最近一条「像规划方案」的助手消息；找不到则取最后一条助手消息。"""
    assistant_msgs = [m for m in (history or [])
                      if isinstance(m, dict) and m.get("role") == "assistant"]
    # 优先：从后往前找包含规划特征词的那条（避免导出到规划后的闲聊）
    for m in reversed(assistant_msgs):
        text = _msg_text(m)
        if text and sum(k in text for k in _PLAN_MARKERS) >= 2:
            return text
    # 兜底：最后一条助手消息
    for m in reversed(assistant_msgs):
        text = _msg_text(m)
        if text:
            return text
    return ""


def _history_lines(history: List[dict]):
    """把 Gradio messages 历史转成 (role_label, content) 列表。"""
    out = []
    for m in history or []:
        if not isinstance(m, dict):
            continue
        role = "用户" if m.get("role") == "user" else "助手"
        content = m.get("content")
        if isinstance(content, list):  # 兼容富文本格式
            content = "".join(
                (c.get("text", "") if isinstance(c, dict) else str(c)) for c in content
            )
        out.append((role, str(content or "")))
    return out


# ====================== Markdown ======================
def export_chat_markdown(history: List[dict], username: str = "user") -> str:
    """导出为 Markdown 文件，返回文件路径。"""
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = EXPORT_DIR / f"旅行规划_{_safe_name(username)}_{ts}.md"

    lines = [
        f"# 旅行规划对话记录",
        f"\n> 用户：{username}　导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n",
    ]
    for role, content in _history_lines(history):
        lines.append(f"\n## 🧑 {role}" if role == "用户" else f"\n## 🤖 {role}")
        lines.append(content)
    path.write_text("\n".join(lines), encoding="utf-8")
    logger.info("已导出 Markdown：%s", path)
    return str(path)


# ====================== PDF ======================
_FONT = "STSong-Light"
_EMOJI_FONT = "EmojiFont"
_font_ready = False
_emoji_font_ok = False


def _ensure_font():
    global _font_ready, _emoji_font_ok
    if _font_ready:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont as _RLTTFont

    pdfmetrics.registerFont(UnicodeCIDFont(_FONT))
    # 注册带 emoji 字形的单色符号字体（Windows 自带 Segoe UI Symbol，覆盖旅行类 emoji，
    # reportlab 可渲染），从而让 PDF 显示出🌤️🚇🍜🏨💰等小图标而非空白方块。
    for p in (r"C:\Windows\Fonts\seguisym.ttf", r"C:\Windows\Fonts\SEGUISYM.TTF",
              "/usr/share/fonts/truetype/ancient-scripts/Symbola_hint.ttf"):
        try:
            if os.path.exists(p):
                pdfmetrics.registerFont(_RLTTFont(_EMOJI_FONT, p))
                _emoji_font_ok = True
                break
        except Exception:
            logger.debug("emoji 字体注册失败：%s", p, exc_info=True)
    _font_ready = True


def _is_emoji_char(o: int) -> bool:
    return (
        0x1F000 <= o <= 0x1FAFF
        or 0x2600 <= o <= 0x27BF
        or 0x2B00 <= o <= 0x2BFF
        or 0x2190 <= o <= 0x21FF
        or o in (0x2605, 0x2708, 0x231A, 0x23F0)
    )


# emoji 单色字形按用途上色，让 PDF 不再是纯黑白（按需扩充）
_EMOJI_COLORS = {
    "🌤": "#F59E0B", "🌤️": "#F59E0B", "☀": "#F59E0B", "⛅": "#F59E0B",
    "🌧": "#3B82F6", "🌦": "#3B82F6", "🌡": "#EF4444",
    "📍": "#DC2626", "🗺": "#0D9488", "🏯": "#16A34A", "🏞": "#16A34A", "⛰": "#16A34A",
    "🚇": "#2563EB", "🚉": "#2563EB", "🚆": "#2563EB", "🚌": "#2563EB", "🚄": "#2563EB",
    "🚗": "#64748B", "🚶": "#64748B", "🚲": "#0EA5E9", "✈": "#0EA5E9",
    "🍜": "#EF4444", "🍽": "#EF4444", "🥢": "#EF4444",
    "🏨": "#7C3AED", "🏠": "#7C3AED",
    "💰": "#CA8A04", "💵": "#CA8A04", "💴": "#CA8A04",
    "⭐": "#EAB308", "🌟": "#EAB308", "★": "#EAB308",
    "📚": "#92400E", "📷": "#6B7280", "📅": "#4F46E5", "🔄": "#0891B2", "📋": "#0891B2",
}
_EMOJI_DEFAULT_COLOR = "#444444"


def _leading_section_color(text: str):
    """若该行以某个小节 emoji 开头（如 🌤️天气/🚇交通），返回对应颜色，否则 None。"""
    t = text.lstrip()
    for pre in ("- ", "· ", "* ", "• "):
        if t.startswith(pre):
            t = t[len(pre):]
            break
    t = t.lstrip()
    return _EMOJI_COLORS.get(t[:1]) if t else None


def _line_color_wrap(text: str) -> str:
    """整行按行首小节图标的颜色上色（小节文字与图标同色，更协调）。"""
    mk = _emoji_markup(text)
    if not _emoji_font_ok:
        return mk
    color = _leading_section_color(text)
    return f'<font color="{color}">{mk}</font>' if color else mk


def _md_inline_fmt(s: str) -> str:
    """把 Markdown 行内语法转成 reportlab 标记：**粗体**→<b>；去掉残留的 * _ ` 等标记符。"""
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"__(.+?)__", r"<b>\1</b>", s)
    s = s.replace("**", "").replace("`", "")
    return s


def _emoji_markup(text: str) -> str:
    """转义 XML 特殊字符；emoji 用 emoji 字体+用途配色内联渲染；并把 **粗体** 等 Markdown 标记转成排版。"""
    if not _emoji_font_ok:
        return _md_inline_fmt(_esc(_strip_emoji(text)))
    out = []
    for ch in text:
        o = ord(ch)
        if o in (0xFE0F, 0x200D):  # 变体选择符 / 零宽连接符：丢弃
            continue
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif _is_emoji_char(o):
            color = _EMOJI_COLORS.get(ch, _EMOJI_DEFAULT_COLOR)
            out.append(f'<font name="{_EMOJI_FONT}" color="{color}">{ch}</font>')
        else:
            out.append(ch)
    return _md_inline_fmt("".join(out))


# PDF 用：把 emoji 小图标换成会渲染的中文标签（内置字体无 emoji 字形，否则显示成空白方块）
_EMOJI_LABELS = {
    "🌤️": "【天气】", "🌤": "【天气】", "☀️": "【天气】", "⛅": "【天气】", "🌧️": "【天气】", "🌦️": "【天气】",
    "📍": "【地点】", "🚇": "【交通】", "🚉": "【交通】", "🚆": "【交通】", "🚌": "【交通】",
    "🚄": "【高铁】", "✈️": "【飞机】", "✈": "【飞机】", "🚗": "【自驾】",
    "🍜": "【美食】", "🍽️": "【美食】", "🥢": "【美食】", "🏨": "【住宿】", "🏠": "【住宿】",
    "💰": "【预算】", "💵": "【花费】", "💴": "【花费】", "🗺️": "【行程】", "🗺": "【行程】",
    "📚": "【攻略】", "📷": "【配图】", "🏯": "·", "🏞️": "·", "⛰️": "·",
    "⭐": "评分", "🌟": "评分", "★": "评分", "📅": "", "🔄": "",
}


def _emoji_to_label(s: str) -> str:
    for k, v in _EMOJI_LABELS.items():
        if k in s:
            s = s.replace(k, v)
    return s


def _strip_emoji(s: str) -> str:
    """先把已知 emoji 换成中文标签，再移除剩余无字形字符，避免 PDF 出现空白方块。"""
    s = _emoji_to_label(s)
    out = []
    for c in s:
        o = ord(c)
        if o > 0xFFFF:
            continue
        if 0x2190 <= o <= 0x21FF or 0x2300 <= o <= 0x27BF or 0x2B00 <= o <= 0x2BFF:
            continue
        if o in (0xFE0F, 0x200D):
            continue
        out.append(c)
    return "".join(out).strip()


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def export_chat_pdf(history: List[dict], username: str = "user") -> str:
    """导出为 PDF 文件，返回文件路径。"""
    _ensure_font()
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = EXPORT_DIR / f"旅行规划_{_safe_name(username)}_{ts}.pdf"

    body = ParagraphStyle("body", fontName=_FONT, fontSize=10.5, leading=16, alignment=TA_LEFT)
    h1 = ParagraphStyle("h1", fontName=_FONT, fontSize=18, leading=24, spaceAfter=6)
    h2 = ParagraphStyle("h2", fontName=_FONT, fontSize=13, leading=20, spaceBefore=10, spaceAfter=4, textColor="#1a5fb4")
    role_s = ParagraphStyle("role", fontName=_FONT, fontSize=12, leading=18, spaceBefore=12, spaceAfter=2, textColor="#444444")
    bullet = ParagraphStyle("bullet", fontName=_FONT, fontSize=10.5, leading=16, leftIndent=12)

    flow = [
        Paragraph("旅行规划记录", h1),
        Paragraph(_esc(f"用户：{username}　导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"), body),
        Spacer(1, 6 * mm),
    ]
    for role, content in _history_lines(history):
        flow.append(Paragraph(f"【{role}】", role_s))
        for raw in content.split("\n"):
            line = _strip_emoji(raw).rstrip()
            if not line:
                flow.append(Spacer(1, 2 * mm))
                continue
            if line.startswith("## "):
                flow.append(Paragraph(_esc(line[3:]), h2))
            elif line.startswith("# "):
                flow.append(Paragraph(_esc(line[2:]), h2))
            elif line.lstrip().startswith(("- ", "· ", "* ")):
                flow.append(Paragraph("• " + _esc(line.lstrip()[2:]), bullet))
            else:
                flow.append(Paragraph(_esc(line), body))

    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        topMargin=18 * mm, bottomMargin=18 * mm, leftMargin=18 * mm, rightMargin=18 * mm,
        title="旅行规划记录",
    )
    doc.build(flow)
    logger.info("已导出 PDF：%s", path)
    return str(path)


# ====================== 仅导出「最终规划方案」 ======================
def export_plan_markdown(history: List[dict], username: str = "user") -> str:
    """只导出最后一条助手消息（最终规划方案）为 Markdown。"""
    plan = _last_plan_text(history)
    if not plan:
        raise ValueError("没有可导出的规划方案，请先生成一次规划。")
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = EXPORT_DIR / f"travel_plan_{_safe_name(username)}_{ts}.md"
    header = (
        "# 旅行规划方案\n\n"
        f"> 导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"
    )
    path.write_text(header + plan, encoding="utf-8")
    logger.info("已导出规划 Markdown：%s", path)
    return str(path)


def export_plan_pdf(history: List[dict], username: str = "user") -> str:
    """只导出最后一条助手消息（最终规划方案）为 PDF。"""
    plan = _last_plan_text(history)
    if not plan:
        raise ValueError("没有可导出的规划方案，请先生成一次规划。")
    _ensure_font()
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image as RLImage

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = EXPORT_DIR / f"travel_plan_{_safe_name(username)}_{ts}.pdf"

    body = ParagraphStyle("body", fontName=_FONT, fontSize=10.5, leading=16, alignment=TA_LEFT)
    h1 = ParagraphStyle("h1", fontName=_FONT, fontSize=18, leading=24, spaceAfter=6)
    h2 = ParagraphStyle("h2", fontName=_FONT, fontSize=13, leading=20, spaceBefore=10, spaceAfter=4, textColor="#1a5fb4")
    bullet = ParagraphStyle("bullet", fontName=_FONT, fontSize=10.5, leading=16, leftIndent=12)

    img_re = re.compile(r"\s*!\[[^\]]*\]\((data:image/[^)]+|https?://[^)]+)\)")
    img_count = [0]

    def _img_flowable(url: str):
        """把图片(支持 data:base64 内嵌 或 http 外链)转成 reportlab Image。失败/超额返回 None。"""
        if img_count[0] >= 15:  # 最多嵌 15 张，避免 PDF 过大/过慢
            return None
        try:
            if url.startswith("data:"):
                # data:image/jpeg;base64,xxxx —— 直接解码，无需联网（内嵌图，导出必带）
                b64 = url.split(",", 1)[1]
                content = base64.b64decode(b64)
            else:
                content = requests.get(url, timeout=8).content
            ir = ImageReader(BytesIO(content))
            iw, ih = ir.getSize()
            if not iw or not ih:
                return None
            # 同时限制宽和高，避免竖图缩放后超出页面可用区域导致 "too large on page"
            max_w, max_h = 110 * mm, 150 * mm
            w = min(max_w, iw)
            h = w * ih / iw
            if h > max_h:
                h = max_h
                w = h * iw / ih
            img_count[0] += 1
            return RLImage(BytesIO(content), width=w, height=h)
        except Exception:
            logger.debug("PDF 图片下载失败：%s", url, exc_info=True)
            return None

    flow = [
        Paragraph("旅行规划方案", h1),
        Paragraph(_esc(f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}"), body),
        Spacer(1, 6 * mm),
    ]
    for raw in plan.split("\n"):
        m = img_re.match(raw)
        if m:
            img = _img_flowable(m.group(1))
            if img is not None:
                flow.append(img)
                flow.append(Spacer(1, 2 * mm))
            continue
        line = raw.rstrip()
        if not line.strip():
            flow.append(Spacer(1, 2 * mm))
            continue
        hm = re.match(r"^\s*(#{1,6})\s+(.*)$", line)  # 任意级别标题 #~######
        if hm:
            flow.append(Paragraph(_emoji_markup(hm.group(2)), h2))
        elif line.lstrip().startswith(("- ", "· ", "* ", "+ ")):
            txt = line.lstrip()[2:]
            flow.append(Paragraph("• " + _line_color_wrap(txt), bullet))
        else:
            flow.append(Paragraph(_line_color_wrap(line), body))

    doc = SimpleDocTemplate(
        str(path), pagesize=A4,
        topMargin=18 * mm, bottomMargin=18 * mm, leftMargin=18 * mm, rightMargin=18 * mm,
        title="旅行规划方案",
    )
    doc.build(flow)
    logger.info("已导出规划 PDF：%s", path)
    return str(path)

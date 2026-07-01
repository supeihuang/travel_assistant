"""
联网攻略搜索工具
— 通过 DuckDuckGo lite（无需 key/登录）搜索公开旅游攻略，
  返回标题/摘要/来源，供规划时提炼「必去、避坑、美食、季节」等要点。

说明：仅检索公开可访问的攻略（知乎/搜狐/马蜂窝/游记站等）；
小红书/抖音等需登录且禁止抓取的平台不在范围内。
"""
import logging

import requests

from travel_assistant.tools.cache import cache_get, cache_set, make_key
from travel_assistant.tools.registry import mcp

logger = logging.getLogger(__name__)

_DDG_LITE = "https://lite.duckduckgo.com/lite/"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)


@mcp.tool(
    name="search_travel_guide",
    description="联网搜索公开旅游攻略（必去/避坑/美食/季节等要点），用于规划参考",
)
def search_travel_guide(query: str, top_n: int = 6) -> str:
    """query 一般传目的地，如「成都」。返回若干条公开攻略的标题+摘要+来源。"""
    query = (query or "").strip()
    if not query:
        return "请提供要搜索攻略的目的地。"
    ckey = make_key("guide", [query, int(top_n)])
    cached = cache_get(ckey)
    if cached is not None:
        return cached
    results = _ddg_search(f"{query} 旅游攻略 必去 避坑 美食", int(top_n))
    if isinstance(results, str):  # 出错信息
        return results
    if not results:
        return f"未搜到「{query}」的公开攻略，可换个说法重试。"

    lines = [f"【联网攻略 - {query}】（公开来源，仅供参考）"]
    for i, (title, snippet, href) in enumerate(results, 1):
        lines.append(f"{i}. {title}")
        if snippet:
            lines.append(f"   摘要：{snippet[:180]}")
        lines.append(f"   来源：{href}")
    lines.append("（请从以上攻略中提炼必去/避坑/美食/季节建议，融入行程规划）")
    result = "\n".join(lines)
    cache_set(ckey, result, ttl=3600)
    return result


# ====================== 攻略全文抓取 + 导入知识库 ======================
def _ddg_search(query: str, top_n: int = 6):
    """DuckDuckGo lite 搜索，返回 [(标题, 摘要, 链接)]；出错返回错误字符串。"""
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return "未安装 beautifulsoup4，无法解析攻略页面（请 pip install beautifulsoup4）。"
    try:
        resp = requests.post(
            _DDG_LITE, data={"q": query},
            headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=20,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        out = []
        for a in soup.select("a.result-link"):
            href = a.get("href", "")
            title = a.get_text(" ", strip=True)
            if not href or "duckduckgo.com" in href or not title or title == "more info":
                continue
            snippet = ""
            tr = a.find_parent("tr")
            if tr:
                sn = tr.find_next("td", class_="result-snippet")
                if sn:
                    snippet = sn.get_text(" ", strip=True)
            out.append((title, snippet, href))
            if len(out) >= int(top_n):
                break
        return out
    except Exception as e:
        logger.warning("攻略搜索失败", exc_info=True)
        return f"攻略搜索失败：{e}"


def _fetch_article_text(url: str, max_chars: int = 8000) -> str:
    """抓取网页正文（去脚本/导航），返回纯文本。失败返回空串。"""
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return ""
    try:
        r = requests.get(
            url, headers={"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"},
            timeout=12,
        )
        r.raise_for_status()
        r.encoding = r.apparent_encoding or r.encoding
        soup = BeautifulSoup(r.text, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript"]):
            tag.decompose()
        main = soup.find("article") or soup.find("main") or soup.body or soup
        text = main.get_text("\n", strip=True)
        lines = [ln.strip() for ln in text.split("\n") if len(ln.strip()) > 1]
        return "\n".join(lines)[:max_chars]
    except Exception:
        logger.debug("抓取正文失败：%s", url, exc_info=True)
        return ""


@mcp.tool(
    name="ingest_travel_cases",
    description="联网检索某目的地的优秀旅游攻略/行程案例并抓取全文，导入知识库(RAG)，供后续规划参考",
)
def ingest_travel_cases(city: str, top_n: int = 5) -> str:
    """city 传目的地（如 成都）。会抓取若干篇公开攻略全文并入库。"""
    city = (city or "").strip()
    if not city:
        return "请提供要导入攻略的目的地。"
    results = _ddg_search(f"{city} 旅游攻略 行程 路线 几日游", int(top_n) + 3)
    if isinstance(results, str):
        return results
    if not results:
        return f"未搜到「{city}」的攻略，可换个说法重试。"

    texts, imported = [], []
    for title, _snippet, url in results:
        body = _fetch_article_text(url)
        if body and len(body) > 300:  # 太短的多半是没抓到正文
            texts.append(f"《{title}》（来源：{url}）\n{body}")
            imported.append(title)
        if len(texts) >= int(top_n):
            break

    if not texts:
        return f"搜到了「{city}」的攻略，但正文抓取失败（部分站点需登录/反爬）。可换关键词或手动上传文档。"

    try:
        from travel_assistant.rag.vector_store import add_texts_to_db
        n = add_texts_to_db(texts, source=f"web:{city}")
    except Exception as e:
        logger.warning("导入知识库失败", exc_info=True)
        return f"攻略已抓取但导入知识库失败：{e}"

    if n <= 0:
        return "攻略已抓取，但写入知识库失败（检查向量库/Embedding 是否正常）。"
    titles = "\n".join(f"  · {t}" for t in imported)
    return (
        f"✅ 已为「{city}」导入 {len(texts)} 篇优秀攻略、{n} 个知识片段到知识库：\n{titles}\n"
        "之后规划时开启「启用知识库」，即可参考这些真实攻略。"
    )

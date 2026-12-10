"""web_search 插件：免 key 的网页搜索，可选 Tavily / Serper。

- 默认免 key：360 搜索 → Bing → DuckDuckGo HTML → DuckDuckGo Lite 逐级兜底；
- 配了 ``TAVILY_API_KEY`` / ``SERPER_API_KEY`` 时优先用付费 API（key 不配就整段跳过）；
- 多后端逐级兜底，全挂了才报错；
- 搜索逻辑抽成模块级 ``search``，测试时注入 MockTransport client，不联网。

为什么把 360 排第一（实测，2026-12）：

* 中文长句在 Bing 上会被切错词 —— 搜「终末地 火系干员」时 cn.bing 返回的是
  「终（汉语文字）_百度百科」，一条相关结果都没有；
* 换成 ``www.so.com`` 后同一条查询能拿到「终末地V1.1版本火系全角色养成攻略汇总」，
  「11月中国制造业PMI升至49.4%」这种需要核对数字的问题也能直接命中官方口径；
* DDG 在国内基本连不上，只留作最后兜底。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from ..core.plugin import Context, Plugin
from ..core.text import expand_query, polish_query, score_overlap

__all__ = [
    "SearchHit",
    "WebSearchPlugin",
    "format_hits",
    "parse_bing",
    "parse_ddg_html",
    "parse_ddg_lite",
    "parse_so360",
    "resolve_so360_url",
    "search",
]

#: 头部结果与查询词的重合率低于这个值就认为「答非所问」，换下一个后端再试。
#: 实测 cn.bing 对「终末地 火系干员」会回「终（汉语文字）_百度百科」，重合率 0%，
#: 这种结果直接给模型看，它只会照着念出无关内容。
_MIN_RELEVANCE = 0.34

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass
class SearchHit:
    title: str
    url: str
    snippet: str = ""

    def render(self, index: int) -> str:
        return f"{index}. {self.title}\n   {self.url}\n   {self.snippet}".rstrip()


def format_hits(backend: str, hits: list[SearchHit], note: str = "") -> str:
    lines = [f"搜索后端: {backend}，共 {len(hits)} 条结果"]
    if note:
        lines.append(f"注意: {note}")
    lines.extend(hit.render(i) for i, hit in enumerate(hits, 1))
    return "\n".join(lines)


def _relevance(query: str, hits: list[SearchHit]) -> float:
    """头部结果和查询词的词元重合率（0~1），用来判断这个后端是不是在答非所问。"""
    if not hits:
        return 0.0
    return max(score_overlap(query, f"{hit.title} {hit.snippet}") for hit in hits)


#: 360 的结果链接是 ``www.so.com/link?m=...`` 跳转页（约 300 字节），真实地址写在 JS 里。
#: 不还原的话，模型会把这条又长又不稳定的链直接贴给用户。
_SO360_REDIRECT = re.compile(
    r"""window\.location\.replace\(\s*["']([^"']+)["']\s*\)"""
    r"""|http-equiv=["']?refresh["']?[^>]*?URL=['"]?([^"'>\s]+)""",
    re.IGNORECASE,
)


def resolve_so360_url(client: httpx.Client, url: str) -> str:
    """把 ``so.com/link?m=...`` 还原成真实地址；失败就原样返回，不影响主流程。"""
    if "so.com/link" not in url:
        return url
    try:
        response = client.get(url)
    except Exception:  # noqa: BLE001 - 还原失败不值得让整次搜索失败
        return url
    match = _SO360_REDIRECT.search(response.text or "")
    if not match:
        return url
    target = match.group(1) or match.group(2)
    return target if target.startswith("http") else url


def _resolve_links(client: httpx.Client, hits: list[SearchHit]) -> list[SearchHit]:
    return [SearchHit(hit.title, resolve_so360_url(client, hit.url), hit.snippet) for hit in hits]


def _clean(text: str, limit: int = 200) -> str:
    """压掉多余空白并截断：360 的摘要常带一长串站点导航，喂给模型只是噪声。"""
    out = " ".join((text or "").split())
    return out[:limit].rstrip() + "…" if len(out) > limit else out


def _unwrap_ddg(href: str) -> str:
    """DDG 结果是 /l/?uddg=<真实地址> 的跳转，这里还原。"""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg")
        if target:
            return unquote(target[0])
    return href


def parse_ddg_html(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 html.duckduckgo.com 的结果页。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    for block in soup.select("div.result"):
        link = block.select_one("a.result__a")
        if link is None:
            continue
        url = _unwrap_ddg(link.get("href", ""))
        if not url.startswith("http"):
            continue
        snippet = block.select_one(".result__snippet")
        hits.append(SearchHit(_clean(link.get_text()), url, _clean(snippet.get_text() if snippet else "")))
        if len(hits) >= limit:
            break
    return hits


def parse_ddg_lite(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 lite.duckduckgo.com 的结果页（表格结构）。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    for link in soup.select("a.result-link"):
        url = _unwrap_ddg(link.get("href", ""))
        if not url.startswith("http"):
            continue
        row = link.find_parent("tr")
        snippet = ""
        if row is not None:
            cell = row.select_one("td.result-snippet")
            snippet = _clean(cell.get_text()) if cell else ""
        hits.append(SearchHit(_clean(link.get_text()), url, snippet))
        if len(hits) >= limit:
            break
    return hits


def parse_bing(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 cn.bing.com / www.bing.com 的结果页。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    for block in soup.select("li.b_algo"):
        link = block.select_one("h2 a")
        if link is None:
            continue
        url = link.get("href", "")
        if not url.startswith("http"):
            continue
        snippet = block.select_one(".b_caption p") or block.select_one("p")
        hits.append(SearchHit(_clean(link.get_text()), url, _clean(snippet.get_text() if snippet else "")))
        if len(hits) >= limit:
            break
    return hits


def parse_so360(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 www.so.com 的结果页（``li.res-list``）。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    for block in soup.select("li.res-list"):
        # 广告位也挂 res-list，靠 data-result-type 区分
        if "ad" in str(block.get("data-result-type") or "").lower():
            continue
        link = block.select_one("h3.res-title a") or block.select_one("h3 a")
        if link is None:
            continue
        url = link.get("href", "")
        if not url.startswith("http"):
            continue
        desc = block.select_one("p.res-desc") or block.select_one(".res-desc")
        hits.append(SearchHit(_clean(link.get_text()), url, _clean(desc.get_text() if desc else "")))
        if len(hits) >= limit:
            break
    return hits


def _tavily(client: httpx.Client, query: str, limit: int, api_key: str) -> list[SearchHit]:
    response = client.post(
        "https://api.tavily.com/search",
        json={"api_key": api_key, "query": query, "max_results": limit, "search_depth": "basic"},
    )
    response.raise_for_status()
    payload = response.json()
    return [
        SearchHit(item.get("title", ""), item.get("url", ""), _clean(item.get("content", "")))
        for item in payload.get("results", [])[:limit]
    ]


def _serper(client: httpx.Client, query: str, limit: int, api_key: str) -> list[SearchHit]:
    """Serper.dev（Google 结果代理）：配了 SERPER_API_KEY 才走这条路。"""
    response = client.post(
        "https://google.serper.dev/search",
        headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
        json={"q": query, "num": limit},
    )
    response.raise_for_status()
    payload = response.json()
    return [
        SearchHit(item.get("title", ""), item.get("link", ""), _clean(item.get("snippet", "")))
        for item in payload.get("organic", [])[:limit]
        if item.get("link")
    ]


# 后端表：名字 -> (URL, 解析器)
# 顺序按「中文召回质量 + 国内可达性」排：360 对中文长句最稳，Bing 兜底，DDG 最后。
# 关键词统一走 params 交给 httpx 编码：中文、空格、& 都不会把查询拆坏。
_BACKENDS: tuple[tuple[str, str, Callable[[str, int], list[SearchHit]]], ...] = (
    ("so360", "https://www.so.com/s", parse_so360),
    ("bing", "https://cn.bing.com/search", parse_bing),
    ("duckduckgo-html", "https://html.duckduckgo.com/html/", parse_ddg_html),
    ("duckduckgo-lite", "https://lite.duckduckgo.com/lite/", parse_ddg_lite),
)


def search(
    client: httpx.Client,
    query: str,
    limit: int = 5,
    tavily_key: str | None = None,
    serper_key: str | None = None,
) -> str:
    """执行搜索并返回可直接回灌给模型的纯文本。"""
    query = (query or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    # 真实模型偶尔会把整句丢进来（「牛来是啥原因急得喊妈妈？」），
    # 中文搜索引擎对这种长句切词很差，先在工具侧兜一层清洗。
    cleaned = polish_query(query)
    if cleaned and len(cleaned) >= 2:
        query = cleaned
    # 再补梗表里的上下文词：模型不一定知道「咕咕嘎嘎」要配「什么梗 出处」才搜得准
    query = expand_query(query)
    limit = max(1, min(int(limit or 5), 10))

    errors: list[str] = []
    for name, call, key in (("tavily", _tavily, tavily_key), ("serper", _serper, serper_key)):
        if not key:
            continue
        try:
            hits = call(client, query, limit, key)
            if hits:
                return format_hits(name, hits)  # 付费 API 结果质量稳定，直接采用
            errors.append(f"{name}: 返回 0 条结果")
        except Exception as exc:  # noqa: BLE001 - 后端失败要能降级
            errors.append(f"{name}: {type(exc).__name__}: {exc}")

    # 免费后端会「有结果但答非所问」（拿「终」的百科词条回「终末地 火系干员」），
    # 所以先按相关度挑：够相关就立刻返回，不够就先记下最好的，继续问下一个后端。
    best: tuple[float, str, list[SearchHit]] | None = None
    for name, url, parser in _BACKENDS:
        try:
            response = client.get(url, params={"q": query})
            response.raise_for_status()
            hits = parser(response.text, limit)
            if not hits:
                errors.append(f"{name}: 解析到 0 条结果")
                continue
            score = _relevance(query, hits)
            if score >= _MIN_RELEVANCE:
                return format_hits(name, _resolve_links(client, hits))
            if best is None or score > best[0]:
                best = (score, name, hits)
            errors.append(f"{name}: 结果与查询重合度仅 {score:.0%}，继续换后端")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")

    if best is not None:
        score, name, hits = best
        return format_hits(
            name,
            _resolve_links(client, hits),
            note=(
                f"这些结果和查询词的重合度只有 {score:.0%}，可能不是你要找的；"
                "可以把关键词写得更具体（例如加上作品名 / 年份 / 人物全名）再搜一次。"
            ),
        )

    raise RuntimeError("所有搜索后端均失败 → " + "; ".join(errors[-4:]))


class WebSearchPlugin(Plugin):
    """注册 ``web_search`` 工具（免 key 可用，Serper / Tavily 可选加速）。"""

    name = "web_search"
    version = "0.2.0"

    def apply(self, ctx: Context) -> None:
        proxy = ctx.get_config("proxy") or os.getenv("DSH_MIN_PROXY") or None
        client = httpx.Client(
            # 连接阶段快速失败（5s），避免某个后端被墙时整轮等满超时
            timeout=httpx.Timeout(float(ctx.get_config("timeout", 20)), connect=5.0),
            follow_redirects=True,
            proxy=proxy,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        ctx.on_dispose(client.close)
        tavily_key = ctx.get_config("tavily_api_key") or os.getenv("TAVILY_API_KEY")
        serper_key = ctx.get_config("serper_api_key") or os.getenv("SERPER_API_KEY")
        default_limit = int(ctx.get_config("limit", 5))

        @ctx.tool(
            name="web_search",
            description=(
                "联网搜索网页，返回标题 / 链接 / 摘要。需要最新事实、资料链接、"
                "网络热梗出处时先用它；中文问题直接搜，不要先翻译成英文。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词，尽量具体"},
                    "limit": {"type": "integer", "description": "返回条数 1-10，默认 5"},
                },
                "required": ["query"],
            },
        )
        def web_search(query: str, limit: int = 0) -> str:
            return search(client, query, limit or default_limit, tavily_key, serper_key)


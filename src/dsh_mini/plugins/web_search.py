"""web_search 插件：免 key 的网页搜索，可选 Tavily。

- 默认免 key：Bing → DuckDuckGo HTML → DuckDuckGo Lite 逐级兜底
  （Bing 放最前是因为国内可直连，DDG 常被墙）；
- 配了 ``TAVILY_API_KEY`` 时优先用 Tavily；
- 多后端逐级兜底，全挂了才报错；
- 搜索逻辑抽成模块级 ``search``，测试时注入 MockTransport client，不联网。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from ..core.plugin import Context, Plugin

__all__ = ["SearchHit", "WebSearchPlugin", "format_hits", "parse_ddg_html", "search"]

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


def format_hits(backend: str, hits: list[SearchHit]) -> str:
    lines = [f"搜索后端: {backend}，共 {len(hits)} 条结果"]
    lines.extend(hit.render(i) for i, hit in enumerate(hits, 1))
    return "\n".join(lines)


def _clean(text: str) -> str:
    return " ".join((text or "").split())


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


# 后端表：名字 -> (URL, 解析器)
# 顺序按国内网络可达性排：Bing 通常直连可用，DuckDuckGo 放后面兜底。
# 关键词统一走 params 交给 httpx 编码：中文、空格、& 都不会把查询拆坏。
_BACKENDS: tuple[tuple[str, str, Callable[[str, int], list[SearchHit]]], ...] = (
    ("bing", "https://cn.bing.com/search", parse_bing),
    ("duckduckgo-html", "https://html.duckduckgo.com/html/", parse_ddg_html),
    ("duckduckgo-lite", "https://lite.duckduckgo.com/lite/", parse_ddg_lite),
)


def search(
    client: httpx.Client,
    query: str,
    limit: int = 5,
    tavily_key: str | None = None,
) -> str:
    """执行搜索并返回可直接回灌给模型的纯文本。"""
    query = (query or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    limit = max(1, min(int(limit or 5), 10))

    errors: list[str] = []
    if tavily_key:
        try:
            hits = _tavily(client, query, limit, tavily_key)
            if hits:
                return format_hits("tavily", hits)
        except Exception as exc:  # noqa: BLE001 - 后端失败要能降级
            errors.append(f"tavily: {type(exc).__name__}: {exc}")

    for name, url, parser in _BACKENDS:
        try:
            response = client.get(url, params={"q": query})
            response.raise_for_status()
            hits = parser(response.text, limit)
            if hits:
                return format_hits(name, hits)
            errors.append(f"{name}: 解析到 0 条结果")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {type(exc).__name__}: {exc}")

    raise RuntimeError("所有搜索后端均失败 → " + "; ".join(errors[-3:]))


class WebSearchPlugin(Plugin):
    """注册 ``web_search`` 工具（免 key 可用）。"""

    name = "web_search"
    version = "0.1.0"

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
        default_limit = int(ctx.get_config("limit", 5))

        @ctx.tool(
            name="web_search",
            description="联网搜索网页，返回标题 / 链接 / 摘要。需要最新事实、资料链接时先用它。",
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
            return search(client, query, limit or default_limit, tavily_key)


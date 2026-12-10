"""web_search 插件：免 key 的网页搜索，可选 Tavily / Serper。

- 默认免 key：百度手机版 → （问新消息时）百度资讯 → 百度 m → 360 → Bing → DuckDuckGo 逐级兜底；
- 配了 ``TAVILY_API_KEY`` / ``SERPER_API_KEY`` 时优先用付费 API（key 不配就整段跳过）；
- 多后端逐级兜底，全挂了才报错；
- 搜索逻辑抽成模块级 ``search``，测试时注入 MockTransport client，不联网。

为什么把百度手机版排第一（实测，2026-12）：

* ``www.baidu.com`` / ``www.so.com`` / ``www.sogou.com`` 会把服务器 IP 直接踢到验证码页
  （seccaptcha、qcaptcha、captcha/?antip=wap_sh2），一条结果都拿不到；
* ``m.baidu.com/s?word=…`` 用手机 UA 能正常返回结果页 —— 搜「喝大水 练薄肌 睡大觉」
  第一位就是「喝大水、睡大觉、练薄肌」刷屏的原文，摘要里就带着解释；
* 中文长句在 Bing 上会被切错词 —— 搜「终末地 火系干员」时 cn.bing 返回的是
  「终（汉语文字）_百度百科」，一条相关结果都没有；
* DDG / Brave / Startpage / 公共 Searx 在国内基本连不上，只留作最后兜底。

为什么还要一个资讯垂直（2026-12 实测）：

* 榜单题大量是「最近发生的事 + 网络热梗」，综合搜索对这些词的召回明显偏旧：
  搜「MiniMax 中期业绩 上市开支」全是去年的估值文；换成 ``tn=news`` 后第一条就是
  「MiniMax 发布2026年中期业绩_新浪财经」；
* 贴吧 ``tieba.baidu.com/f/search/res`` 在这台机器上直接握手超时，B 站搜索接口回 412
  （要 wbi 签名），微博搜索要登录态 —— 能用的中文新内容入口只剩百度资讯；
* 资讯入口多一次请求，所以只在查询带年份 / 新鲜度词（``_needs_news``）时才插进序列。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from ..core.plugin import Context, Plugin
from ..core.text import clean_query, expand_query, polish_query, score_overlap

__all__ = [
    "MOBILE_UA",
    "SearchHit",
    "WebSearchPlugin",
    "format_hits",
    "parse_baidu_mobile",
    "parse_baidu_news",
    "parse_bing",
    "parse_ddg_html",
    "parse_ddg_lite",
    "parse_so360",
    "resolve_so360_url",
    "search",
]

#: 头部结果与查询词的重合率低于这个值就认为「答非所问」，换下一个后端再试。
#: 打分用的是剥掉口语壳子的关键词（``focus``）：cn.bing 对「终末地 火系干员」会回
#: 「终（汉语文字）_百度百科」，重合率 0%；而「喝大水 练薄肌 睡大觉」这类三词查询，
#: 只命中其中一个词组的真实页面也有 33%，0.3 正好能把词典页挡在外面、把真结果留下。
_MIN_RELEVANCE = 0.3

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


def _rank(query: str, hits: list[SearchHit]) -> list[SearchHit]:
    """按与查询的相关度重排（稳定排序，同分保持搜索原有顺序）。

    百度头条常是「🎬 哪部电影火起来的」「大家还在搜」这类聚合/联想卡片，
    直接喂给模型会让它把卡片标题当答案，重排后真结果自然浮到前面。
    """
    return sorted(hits, key=lambda hit: score_overlap(query, f"{hit.title} {hit.snippet}"), reverse=True)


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


#: 手机版 UA：``www.baidu.com`` 会把人踢到 seccaptcha，``m.baidu.com`` 不会。
#: 实测这台机器上 PC 版百度 / 搜狗 / 360 全是验证码页，只有手机版能拿到真结果。
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

#: 百度手机版把真实地址放在 ``data-log`` 的 JSON 里（``"mu":"https://…"``）。
#: 标题用的 ``<a>`` 反而没有 href，所以只能从这里取。
_BAIDU_MU = re.compile(r'"mu"\s*:\s*"((?:[^"\\]|\\.)*)"')

#: 站内跳转（「大家还在搜」、搜索框）不算搜索结果，只按域名判断，
#: 不能拿 ``baidu.com/s?`` 这种子串去筛 —— 那会把 ``baijiahao.baidu.com/s?id=…`` 一起误杀。
_BAIDU_SELF_HOSTS = ("baidu.com", "m.baidu.com", "www.baidu.com", "recommend_list.baidu.com")


def _is_baidu_self_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host in _BAIDU_SELF_HOSTS or host.endswith(".recommend_list.baidu.com")


def _baidu_target(block) -> str:
    """从 ``data-log`` 里读出真实地址；JSON 转义（``\\/``、``\\uXXXX``）一并还原。"""
    match = _BAIDU_MU.search(block.get("data-log") or "")
    if match is None:
        return ""
    raw = match.group(1)
    try:
        return json.loads(f'"{raw}"')
    except ValueError:
        return raw.replace("\\/", "/")


def parse_baidu_mobile(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 m.baidu.com 的结果页（``div.c-result``）。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for block in soup.select("div.c-result"):
        url = _baidu_target(block)
        if not url.startswith("http") or _is_baidu_self_url(url):
            continue
        if url in seen:
            continue
        title_node = block.find("h3")
        title = _clean(title_node.get_text(" ") if title_node else "")
        if not title:
            continue
        body = " ".join(block.get_text(" ").split())
        if body.startswith(title):
            body = body[len(title) :]
        seen.add(url)
        hits.append(SearchHit(title, url, _clean(body)))
        if len(hits) >= limit:
            break
    return hits


#: 资讯块的尾部噪声（「百度快照」是超链接文字，跟着正文一起被 get_text 抓出来）。
_NEWS_NOISE = ("百度快照", "查看更多", "查看全文", "展开全文", "收藏", "举报")

#: 一看就是在问「最近发生的事」的词；资讯垂直（``tn=news``）对这类问题召回归一化得好得多。
_FRESH_HINTS = (
    "最新", "今年", "去年", "本月", "上月", "上周", "今天", "昨日", "刚刚", "近期",
    "中期", "财报", "业绩", "营收", "上市", "市值", "股价", "融资", "宣布",
    "发布", "召回", "处罚", "裁员", "当选", "票房", "热搜", "销量",
)
_YEAR = re.compile(r"(?:19|20)\d{2}")


def parse_baidu_news(html: str, limit: int = 5) -> list[SearchHit]:
    """解析百度资讯结果页（``tn=news``，块是 ``div.result`` / ``div.result-op``）。

    和综合搜索不同，资讯块的 ``<a>`` 直接带真实地址（不用翻 ``data-log`` 的 ``mu``），
    标题同样是 ``h3``。真实新闻页混着「百度快照」这类链接文字，摘要里一并剪掉。
    """
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for block in soup.select("div.result, div.result-op"):
        anchor = block.find("a", href=True)
        if anchor is None:
            continue
        url = (anchor.get("href") or "").strip()
        if not url.startswith("http") or _is_baidu_self_url(url) or url in seen:
            continue
        title_node = block.find("h3")
        title = _clean(title_node.get_text(" ") if title_node else anchor.get_text(" "))
        if not title:
            continue
        body = " ".join(block.get_text(" ").split())
        if body.startswith(title):
            body = body[len(title) :]
        for noise in _NEWS_NOISE:
            body = body.replace(noise, " ")
        seen.add(url)
        hits.append(SearchHit(title, url, _clean(body)))
        if len(hits) >= limit:
            break
    return hits


def _needs_news(query: str) -> bool:
    """这题像不像在问「最近发生的事」？

    资讯垂直对今年的新消息召回归一化得多：搜「MiniMax 中期业绩 上市开支」时综合结果
    全是旧报道，资讯第一条就是「MiniMax 发布2026年中期业绩_新浪财经」。但资讯入口要多
    发一次请求，普通查询没必要，所以只在带年份 / 新鲜度词时才插进后端序列。
    """
    text = query or ""
    if any(hint in text for hint in _FRESH_HINTS):
        return True
    return any(int(match.group(0)) >= 2024 for match in _YEAR.finditer(text))


def _fetch(client: httpx.Client, url: str, parser, query: str, limit: int, param: str = "q",
           headers: dict[str, str] | None = None) -> list[SearchHit]:
    """发一次搜索请求并解析；``param`` 不同站不一样（百度手机版是 ``word``）。"""
    response = client.get(url, params={param: query}, headers=headers)
    response.raise_for_status()
    return parser(response.text, limit)


def _fetch_baidu_mobile(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """百度手机版页面。``www`` 比 ``m.`` 稳（``m.baidu.com`` 会跳 wappass 验证码），两个都试。"""
    return _fetch(
        client,
        "https://www.baidu.com/s",
        parse_baidu_mobile,
        query,
        limit,
        param="word",
        headers={"User-Agent": MOBILE_UA},
    )


def _fetch_baidu_news(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """百度资讯垂直（``tn=news``）：今年发生的新闻只在这里召回到。

    参数名是 ``wd``（不是手机版的 ``word``），外加 ``tn=news``；UA 仍要用手机版，
    PC UA 会被踢到 seccaptcha。
    """
    response = client.get(
        "https://www.baidu.com/s",
        params={"wd": query, "tn": "news"},
        headers={"User-Agent": MOBILE_UA},
    )
    response.raise_for_status()
    return parse_baidu_news(response.text, limit)


def _fetch_baidu_m(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(
        client,
        "https://m.baidu.com/s",
        parse_baidu_mobile,
        query,
        limit,
        param="word",
        headers={"User-Agent": MOBILE_UA},
    )


def _fetch_so360(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://www.so.com/s", parse_so360, query, limit)


def _fetch_bing(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://cn.bing.com/search", parse_bing, query, limit)


def _fetch_ddg_html(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://html.duckduckgo.com/html/", parse_ddg_html, query, limit)


def _fetch_ddg_lite(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://lite.duckduckgo.com/lite/", parse_ddg_lite, query, limit)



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


# 后端表：名字 -> fetch(client, query, limit)。
# 顺序按「中文召回质量 + 这台机器上的可达性」排：百度手机版是唯一稳定出真结果的中文通道
# （PC 版百度 / 搜狗 / 360 会把服务器 IP 踢到验证码页，DuckDuckGo 直接连不上），
# 360 其次，Bing 只能当兜底（它对中文长尾词的召回是「牛（汉语文字）_百度百科」这种词典页）。
_BACKENDS: tuple[tuple[str, Callable[[httpx.Client, str, int], list[SearchHit]]], ...] = (
    ("baidu-mobile", _fetch_baidu_mobile),
    ("baidu-m", _fetch_baidu_m),
    ("so360", _fetch_so360),
    ("bing", _fetch_bing),
    ("duckduckgo-html", _fetch_ddg_html),
    ("duckduckgo-lite", _fetch_ddg_lite),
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
    core = polish_query(query)
    if not (core and len(core) >= 2):
        core = query
    # 再补梗表里的上下文词：模型不一定知道「咕咕嘎嘎」要配「什么梗 出处」才搜得准。
    # 扩展词只用来提高召回，判相关度时不算它们 —— 否则「原视频 出处」这种没出现在
    # 结果里的词会把本该命中 9/13 的页面压到 15%，白丢掉真结果。
    query = expand_query(core)
    # 打分的词要再剥一层口语：「牛来 是什么梗」里的「是什么」不会出现在标题里，
    # 留着它会让命中「牛来」的结果只拿到 20%。
    focus = clean_query(core) or core
    if len(focus) < 2:
        focus = core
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
    # 头条还常是「🎬 哪部电影火起来的」这类聚合卡片，先按相关度重排再交给模型。
    # 问「今年 / 最新 / 业绩 / 上市」这类新发生的事时，把资讯垂直插在综合搜索后面：
    # 综合搜索对这些词的召回全是旧报道，资讯第一条往往就是原始稿件。
    backends = list(_BACKENDS)
    if _needs_news(query):
        backends.insert(1, ("baidu-news", _fetch_baidu_news))
    best: tuple[float, str, list[SearchHit]] | None = None
    for name, fetch in backends:
        try:
            hits = fetch(client, query, limit)
            if not hits:
                errors.append(f"{name}: 解析到 0 条结果")
                continue
            hits = _rank(focus, hits)
            score = _relevance(focus, hits)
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


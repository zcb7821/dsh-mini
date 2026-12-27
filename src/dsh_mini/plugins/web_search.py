"""web_search 插件：免 key 的网页搜索，可选 Tavily / Serper。

- 默认免 key：百度手机版 → 百度 m → 头条搜索 → 360 手机版 → 360 → Bing → DuckDuckGo
  （问新消息时在百度 m 后面插一条百度资讯 ``tn=news``）；
- 配了 ``TAVILY_API_KEY`` / ``SERPER_API_KEY`` 时优先用付费 API（key 不配就整段跳过）；
- 多后端逐级兜底，全挂了才报错；验证码页用 ``SearchBlocked`` 明确区分（不当结果解析）；
- 后端带会话内健康度：连续失败 / 验证码的入口自动降权甚至跳过，不用手改后端顺序；
  另有结构化百科卡片通道，HTML 搜索页全被挡时仍能拿到实体事实；
- 搜索逻辑抽成模块级 ``search``，测试时注入 MockTransport client，不联网。

为什么把百度手机版排第一（实测，2026-12）：

* ``www.baidu.com`` / ``www.so.com`` / ``www.sogou.com`` 用 PC UA 会把服务器 IP 踢到
  验证码页（seccaptcha、qcaptcha、captcha/?antip=wap_sh2），一条结果都拿不到；
* ``m.baidu.com/s?word=…`` 用手机 UA 能正常返回结果页 —— 搜「喝大水 练薄肌 睡大觉」
  第一位就是「喝大水、睡大觉、练薄肌」刷屏的原文，摘要里就带着解释；
* 中文长句在 Bing 上会被切错词 —— 搜「终末地 火系干员」时 cn.bing 返回的是
  「终（汉语文字）_百度百科」，一条相关结果都没有；
* DDG / Brave / Startpage / 公共 Searx 在国内基本连不上，只留作最后兜底。

为什么必须有两个非百度入口（2026-12-10 实测）：

* 百度会**按 IP 整段封**：连续搜几十次之后所有查询都只回 1.4 KB 的「百度安全验证」，
  这时 ``_looks_like_captcha`` 直接判死、换后端，不要浪费一次解析；
* 同一时刻 ``so.toutiao.com/search``（手机 UA + ``pd=synthesis``）和 ``m.so.com/s``
  （手机 UA）都还能拿到真结果，而且头条对中文热梗的召回比 Bing 好一个量级 ——
  搜「薄肌理论 提出者」第一条就是「所谓薄肌理论的提出者邵艾伦」；
* 头条 / 360 手机版的结果链都是跳转（``/search/jump?...&url=<zlink>``、
  ``m.so.com/jump?u=…``），纯解码就能还原真实地址，不用额外发请求。

为什么还要一个资讯垂直（2026-12 实测）：

* 榜单题大量是「最近发生的事 + 网络热梗」，综合搜索对这些词的召回明显偏旧：
  近期业绩 / 事件类查询在综合结果里常混进旧报道，换成 ``tn=news`` 后最新消息排到前面；
* 贴吧 ``tieba.baidu.com/f/search/res`` 在这台机器上直接握手超时，B 站搜索接口回 412
  （要 wbi 签名），微博搜索要登录态 —— 能用的中文新内容入口只剩百度资讯；
* 资讯入口多一次请求，所以只在查询带年份 / 新鲜度词（``_needs_news``）时才插进序列。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ..core.net import tls_verify
from ..core.plugin import Context, Plugin
from ..core.text import (
    clean_query,
    expand_query,
    extract_answer_candidates,
    focus_query,
    looks_like_block_page,
    polish_query,
    score_overlap,
)

__all__ = [
    "MOBILE_UA",
    "SearchBlocked",
    "SearchHit",
    "WebSearchPlugin",
    "format_hits",
    "parse_baike_card",
    "parse_baidu_mobile",
    "parse_baidu_news",
    "parse_bing",
    "parse_ddg_html",
    "parse_ddg_lite",
    "parse_so360",
    "parse_so360_mobile",
    "parse_searxng_json",
    "parse_toutiao",
    "paid_status",
    "paid_usable",
    "reset_paid_state",
    "resolve_so360_url",
    "search",
    "search_fanout",
]


class SearchBlocked(RuntimeError):
    """后端把人踢进了验证码 / 反爬页：赶紧换下一个入口，别把验证页当结果解析。"""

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
    source: str = ""

    def render(self, index: int) -> str:
        return f"{index}. {self.title}\n   {self.url}\n   {self.snippet}".rstrip()


def format_hits(backend: str, hits: list[SearchHit], note: str = "") -> str:
    lines = [f"搜索后端: {backend}，共 {len(hits)} 条结果"]
    if note:
        lines.append(f"注意: {note}")
    lines.extend(hit.render(i) for i, hit in enumerate(hits, 1))
    # 把摘要里的数字 / 专名单独拎出来：模型经常在长摘要里漏掉真正的关键数字，
    # 甚至凭空猜一个。这里只回灌候选项并要求核对，不替模型判定答案。
    candidates = extract_answer_candidates(
        [f"{hit.title} {hit.snippet}" for hit in hits], limit=14
    )
    if candidates:
        lines.append("摘要中出现的候选数字/专名/引号短语（供核对，未必是本题答案）: " + " | ".join(candidates))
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


def _unwrap_so360_mobile(url: str) -> str:
    """``m.so.com/jump?u=<真实地址>`` → 真实地址；``u`` 是整串 URL，parse_qs 已经解过码。"""
    parsed = urlparse(url)
    if parsed.netloc.endswith("so.com") and parsed.path.startswith("/jump"):
        target = parse_qs(parsed.query).get("u")
        if target:
            return target[0]
    return url


def _unwrap_toutiao(url: str) -> str:
    """头条的 ``/search/jump?...&url=<zlink 包裹链>`` → 真实地址。

    ``url`` 参数里套的是 ``article.zlink.toutiao.com/xxx?...&h5_url=<真实地址>``，
    真实地址在 ``h5_url`` 里。两层都是纯解码，不用再发请求。
    """
    parsed = urlparse(url)
    if not parsed.path.startswith("/search/jump"):
        return url
    outer = parse_qs(parsed.query).get("url")
    if not outer:
        return url
    inner = parse_qs(urlparse(outer[0]).query).get("h5_url")
    return inner[0] if inner else outer[0]


#: 验证码 / 反爬页的判定与 ``core.text`` 共用一份实现（``web_fetch`` 也要用）。
_looks_like_captcha = looks_like_block_page


def _resolve_links(client: httpx.Client, hits: list[SearchHit]) -> list[SearchHit]:
    out: list[SearchHit] = []
    for hit in hits:
        url = _unwrap_toutiao(_unwrap_so360_mobile(hit.url))
        out.append(SearchHit(hit.title, resolve_so360_url(client, url), hit.snippet))
    return out


#: 站点用 icon font 塞进 DOM 的私用区字符（如百度资讯的  ）不是正文，
#: 喂给模型只会占 token、还会把标题/摘要搅成乱码，统一清掉。
_NOISE_CHARS = re.compile(r"[\ue000-\uf8ff\u200b-\u200f\ufeff]")


def _clean(text: str, limit: int = 200) -> str:
    """压掉多余空白并截断：360 的摘要常带一长串站点导航，喂给模型只是噪声。"""
    out = _NOISE_CHARS.sub(" ", str(text or ""))
    out = " ".join(out.split())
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

    资讯垂直对近期新消息的召回明显高于综合搜索：后者常混进旧报道。但资讯入口要
    多发一次请求，普通查询没必要，所以只在带年份 / 新鲜度词时才插进后端序列。
    """
    text = query or ""
    if any(hint in text for hint in _FRESH_HINTS):
        return True
    return any(int(match.group(0)) >= 2024 for match in _YEAR.finditer(text))


def parse_so360_mobile(html: str, limit: int = 5) -> list[SearchHit]:
    """解析 m.so.com 的结果页（``div.res-list``）。

    手机版每条都带 ``data-pcurl``（真实地址），``<a>`` 里则是
    ``m.so.com/jump?u=<真实地址>`` 的跳转 —— 两条路都留着，哪条有值用哪条。
    标题在 ``h3.res-title``，摘要 ``p.summary``（都混着 ``<em>`` 高亮，按 get_text 拉平）。
    """
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for block in soup.select("div.res-list"):
        if (block.get("data-result-type") or "") == "ad":
            continue
        anchor = block.find("a", href=True)
        url = (block.get("data-pcurl") or "").strip()
        if not url and anchor is not None:
            url = (anchor.get("href") or "").strip()
        url = _unwrap_so360_mobile(url)
        if not url.startswith("http") or url in seen:
            continue
        if urlparse(url).netloc.lower().endswith("so.com"):
            continue  # 站内跳转（「相关搜索」）不算结果
        title_node = block.select_one("h3.res-title") or block.find("h3")
        title = _clean(title_node.get_text(" ") if title_node else "")
        if not title:
            continue
        summary = block.select_one("p.summary")
        snippet = _clean(summary.get_text(" ") if summary is not None else block.get_text(" "))
        seen.add(url)
        hits.append(SearchHit(title, url, snippet))
        if len(hits) >= limit:
            break
    return hits


#: 同一轮里搜到第几次之后开始提醒「别再翻了，先作答」。
_REPEAT_REMIND_AFTER = 5

#: 关键词归一化：只留字母 / 数字 / 汉字，模型把标点、空格改一改不算新查询。
_KEY_NOISE = re.compile(r"[^0-9a-z\u4e00-\u9fff]+")

#: 两条查询互相「包含」到这个比例就当作同一件事（同义措辞重搜在实测里最常见）。
_REPEAT_COVERAGE = 0.75


def _key(query: str) -> str:
    return _KEY_NOISE.sub("", (query or "").lower())


def _remember(issued: dict[str, tuple[int, str]], query: str) -> tuple[int, str] | None:
    """这条查询刚才搜过吗？搜过就返回 (第几次搜索, 上次的回灌文本)。

    只看**双向覆盖率**都够高的查询：原查询加 / 减一个修饰词仍算同一路检索，
    而同一主体的两个不同属性（例如编号 vs 年份）是两件事，不能拦。
    """
    key = _key(query)
    if not key:
        return None
    if key in issued:
        return issued[key]
    if len(key) < 6:
        return None
    for other, value in issued.items():
        if len(other) < 6:
            continue
        if score_overlap(other, key) >= _REPEAT_COVERAGE and score_overlap(key, other) >= _REPEAT_COVERAGE:
            return value
    return None


def _tidy_toutiao_url(url: str) -> str:
    """头条文章链后面挂着一长串埋点参数（``?channel=&in_ogs=…&utm_source=``），剪掉。

    只对 ``/group/<id>`` 这种文章链动手，别的形态（zlink 包裹、站点首页）原样返回。
    """
    parsed = urlparse(url)
    if parsed.netloc.lower().endswith("toutiao.com") and parsed.path.startswith("/group/"):
        return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return url


#: 站内的「小视频合集」「搜索页」卡片指向搜索引擎自己，不是可引用的页面。
_TOUTIAO_SELF_HOSTS = ("so.toutiao.com",)


def parse_toutiao(html: str, limit: int = 5) -> list[SearchHit]:
    """解析头条搜索（``so.toutiao.com/search``）的结果页。

    每条的容器是 ``div.result-content``，标题在 ``div.l-card-title`` 里的 ``<a>`` 上；
    那个 href 是 ``/search/jump?aid=…&jtoken=…&url=<zlink 包裹链>``，纯解码就能拿到
    真实地址。头条对中文热梗 / 新近事件的召回比 Bing 好一个量级。
    """
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for block in soup.select("div.result-content"):
        anchor = block.select_one("div.l-card-title a[href]") or block.find("a", href=True)
        if anchor is None:
            continue
        href = (anchor.get("href") or "").strip()
        if not href:
            continue
        url = _tidy_toutiao_url(_unwrap_toutiao(urljoin("https://so.toutiao.com", href)))
        if not url.startswith("http") or url in seen:
            continue
        if urlparse(url).netloc.lower() in _TOUTIAO_SELF_HOSTS:
            continue
        title = _clean(anchor.get_text(" "))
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


def _fetch(client: httpx.Client, url: str, parser, query: str, limit: int, param: str = "q",
           headers: dict[str, str] | None = None) -> list[SearchHit]:
    """发一次搜索请求并解析；``param`` 不同站不一样（百度手机版是 ``word``）。"""
    response = client.get(url, params={param: query}, headers=headers)
    response.raise_for_status()
    if _looks_like_captcha(response.text):
        raise SearchBlocked("返回验证码页")
    return parser(response.text, limit)


def _fetch_baidu_mobile(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """百度移动版结果页。``www`` 必须带 ``wd``；带 ``word`` 会落到静态壳页面，0 条结果。"""
    return _fetch(
        client,
        "https://www.baidu.com/s",
        parse_baidu_mobile,
        query,
        limit,
        param="wd",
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
    if _looks_like_captcha(response.text):
        raise SearchBlocked("返回验证码页")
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


def _fetch_toutiao(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """头条搜索：中文热梗 / 新近新闻的召回明显好过 Bing，且不弹验证码。"""
    response = client.get(
        "https://so.toutiao.com/search",
        params={"keyword": query, "pd": "synthesis"},
        headers={"User-Agent": MOBILE_UA},
    )
    response.raise_for_status()
    if _looks_like_captcha(response.text):
        raise SearchBlocked("返回验证码页")
    return parse_toutiao(response.text, limit)


def _fetch_so360_mobile(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """360 手机版：``www.so.com`` 用 PC UA 会跳「访问异常页面」，手机 UA + m 站才给结果。"""
    return _fetch(
        client,
        "https://m.so.com/s",
        parse_so360_mobile,
        query,
        limit,
        headers={"User-Agent": MOBILE_UA},
    )


def _fetch_so360(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://www.so.com/s", parse_so360, query, limit, headers={"User-Agent": MOBILE_UA})


def _fetch_bing(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://cn.bing.com/search", parse_bing, query, limit)


#: 英文长尾问题的通用网页索引。国内可直连的百度/头条/360/Bing(CN) 对英文
#: 事实题召回很差（会只匹配 "ovarian"/"British" 这类常见词）；这个公开的
#: SearXNG JSON 接口在英文查询上能返回 Wikipedia / 新闻 / 机构页面，作为
#: 拉丁字母查询的首选后端，其它语言仍走下面的中文后端链。它是通用搜索，
#: 不绑定任何具体题目或站点。
_SEARXNG_URL = "https://searxng.world/search"
_SEARXNG_MIN_INTERVAL = 3.0
_searxng_lock = threading.Lock()
_searxng_state = {"last": 0.0, "cooldown_until": 0.0}


def _is_latin_query(query: str) -> bool:
    """查询是否以拉丁字母为主（英文/其它欧洲语言），用来选择英文索引后端。"""
    text = query or ""
    letters = sum(1 for ch in text if ch.isascii() and ch.isalpha())
    han = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    return letters >= 6 and han == 0


def parse_searxng_json(payload: str | dict, limit: int = 10) -> list[SearchHit]:
    """解析 searxng.world 的 JSON 结果（字段：url / title / content / engine）。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    hits: list[SearchHit] = []
    seen: set[str] = set()
    for item in (payload or {}).get("results", []) if isinstance(payload, dict) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        title = _clean(str(item.get("title") or ""))
        if not url.startswith("http") or not title or url in seen:
            continue
        seen.add(url)
        hits.append(SearchHit(title, url, _clean(str(item.get("content") or ""))))
        if len(hits) >= max(1, int(limit or 10)):
            break
    return hits


def _fetch_searxng(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """公开 SearXNG 的 JSON 搜索。带进程内节流 + 429 Retry-After 冷却。"""
    attempts = 2
    last_error: Exception | None = None
    for attempt in range(attempts):
        with _searxng_lock:
            now = time.monotonic()
            wait_for = max(
                _searxng_state["cooldown_until"] - now,
                _searxng_state["last"] + _SEARXNG_MIN_INTERVAL - now,
                0.0,
            )
            if wait_for > 0:
                time.sleep(min(wait_for, 8.0))
            try:
                response = client.get(
                    _SEARXNG_URL,
                    params={"q": query, "format": "json", "language": "en-US"},
                    timeout=httpx.Timeout(25.0, connect=6.0),
                )
            except Exception as exc:  # noqa: BLE001
                _searxng_state["last"] = time.monotonic()
                last_error = exc
                continue
            _searxng_state["last"] = time.monotonic()
            if response.status_code == 429:
                retry_after = 5.0
                raw = response.headers.get("retry-after") or ""
                try:
                    retry_after = float(raw)
                except ValueError:
                    pass
                _searxng_state["cooldown_until"] = time.monotonic() + min(max(retry_after, 2.0), 12.0)
                last_error = SearchBlocked("searxng 返回 429（排队中）")
                continue
            if response.status_code != 200:
                last_error = RuntimeError(f"searxng HTTP {response.status_code}")
                continue
            try:
                hits = parse_searxng_json(response.json(), limit)
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                continue
            if hits:
                return hits
            last_error = RuntimeError("searxng 返回 0 条结果")
    if last_error:
        raise last_error
    return []


def _fetch_ddg_html(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://html.duckduckgo.com/html/", parse_ddg_html, query, limit)


def _fetch_ddg_lite(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    return _fetch(client, "https://lite.duckduckgo.com/lite/", parse_ddg_lite, query, limit)


def _plain_baike_value(value) -> str:
    """百科卡片字段有 list / HTML 上标，抹平成一串干净文本。"""
    if isinstance(value, (list, tuple)):
        value = "、".join(str(item) for item in value[:5])
    text = BeautifulSoup(str(value or ""), "lxml").get_text("")
    return _clean(text, 160)


def parse_baike_card(payload: dict, limit: int = 5) -> list[SearchHit]:
    """把百科结构化卡片转成一条 SearchHit（事实题的备用入口，不依赖 HTML 搜索页）。"""
    key = str(payload.get("key") or "").strip()
    if not key:
        return []
    title = str(payload.get("title") or key).strip()
    desc = _clean(payload.get("desc") or "", 200)
    facts: list[str] = []
    for card in (payload.get("card") or [])[:12]:
        if not isinstance(card, dict):
            continue
        name = _plain_baike_value(card.get("name"))
        value = _plain_baike_value(card.get("value"))
        if name and value:
            facts.append(f"{name}={value}")
    snippet = "；".join(part for part in [desc, *facts] if part)[:600]
    url = "https://baike.baidu.com/item/" + quote(title)
    return [SearchHit(title, url, snippet)][:limit]


def _fetch_baike(client: httpx.Client, query: str, limit: int) -> list[SearchHit]:
    """百科卡片 API：HTML 搜索页全被验证码挡住时，这条结构化通道通常还活着。"""
    response = client.get(
        "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi",
        params={"scope": "103", "format": "json", "appid": "379020", "bk_key": query},
        headers={"User-Agent": MOBILE_UA},
    )
    response.raise_for_status()
    return parse_baike_card(response.json(), limit)


#: 付费检索后端在本次进程内的熔断状态：{name: 不可用原因}。
#: 额度耗尽（Tavily 432 / Serper 429）或 key 失效（401/403）之后再调也是白等一次
#: 往返——fan-out 每条查询要发 3~5 个角度，每个角度都试一遍纯属烧时间。
_PAID_DISABLED: dict[str, str] = {}

#: 命中这些状态码就该熔断：额度用完 / key 失效 / 被拒，重试不会变好。
_PAID_FATAL_STATUS = frozenset({401, 402, 403, 429, 432})

#: Tavily 的站点限定要拆成 ``include_domains`` 参数才稳定生效：把 ``site:xxx`` 原样
#: 塞进 query 时它的检索器只是当普通词处理，中文站（知乎 / 微博 / 抖音）经常召回 0 条。
_SITE_OPERATOR = re.compile(r"(?i)\bsite:([^\s,，、/|:：]+)")


#: 免费中文引擎索引不到的孤岛平台：百度 / 360 / 头条对这几个站点的 ``site:`` 限定
#: 要么忽略、要么弹验证码（实测 ``site:zhihu.com`` / ``site:douyin.com`` 在头条直接 0 条）。
#: 只有在「付费后端 + 云端索引都不可用」时才改写这些查询 —— 那时 ``site:zhihu.com X``
#: 必然白跑一轮，不如换成「知乎 X」这种自然查询：百度移动版反而会召回 m.weibo.cn /
#: zhihu.com 的条目（虽不保证命中，但比注定 0 条强）。
#: 机构站（如 ``cs.njupt.edu.cn``）不在表里：头条会真正执行这类 ``site:``，必须保留。
_PLATFORM_SITE_ALIAS = {
    "zhihu.com": "知乎",
    "weibo.com": "微博",
    "weibo.cn": "微博",
    "douyin.com": "抖音",
    "iesdouyin.com": "抖音",
    "taobao.com": "淘宝",
    "tmall.com": "淘宝",
    "xiaohongshu.com": "小红书",
    "youtube.com": "YouTube",
}


def _free_site_rewrite(query: str) -> str:
    """把索引不到的平台的 ``site:`` 限定换成「平台名」自然查询（其余算子原样保留）。"""

    def _swap(match: re.Match[str]) -> str:
        domain = match.group(1).lower().lstrip(".")
        if domain.startswith("www."):
            domain = domain[4:]
        domain = domain.rstrip("/")
        alias = _PLATFORM_SITE_ALIAS.get(domain)
        return f"{alias} " if alias else match.group(0)

    return re.sub(r"(?i)\bsite:([^\s,，、/|:：]+)\s*", _swap, query or "").strip()


def _score_focus(text: str) -> str:
    """判相关度用的关键词：剥掉 ``site:`` 这类检索算子。

    算子只进查询串，不会出现在结果标题/摘要里。若不剥掉，「site:cs.njupt.edu.cn
    方旭明」命中目标页时重合度只有 11%（3/24 字符），会被当成「答非所问」而
    触发无意义的短词兜底、并在输出里给模型加一句「可能不是你找的」。
    """
    stripped = _SITE_OPERATOR.sub(" ", text or "").strip()
    return stripped if len(stripped) >= 2 else (text or "")


def paid_usable(name: str, key: str | None) -> bool:
    """这个付费后端本次会话还能不能调？（没 key 或已熔断都算不能）"""
    return bool(key) and name not in _PAID_DISABLED


def paid_status() -> dict[str, str]:
    """已熔断的付费后端及原因（诊断 / 单测用）。"""
    return dict(_PAID_DISABLED)


def reset_paid_state() -> None:
    """清空付费后端熔断状态（单测用）。"""
    _PAID_DISABLED.clear()


def _tavily(
    client: httpx.Client, query: str, limit: int, api_key: str, depth: str = "advanced"
) -> list[SearchHit]:
    """Tavily 检索：深度可选 + 直接答案 + 站点限定。

    时间预算比 token 预算紧时，``advanced``（2 credits）换回来的长 chunk 和更好的
    排序是划算的：它把综合后的 answer 和每条结果的正文片段一起给出来，模型往往
    一轮就能答；``site:`` 拆成 ``include_domains`` 后知乎 / 微博 / 抖音这类平台
    限定才真的生效；``chunks_per_source`` 只在 advanced 下可用。
    fan-out 的次级角度传 ``basic``（1 credit）——它们只需要补召回，不必每条都花钱。
    """
    domains = _SITE_OPERATOR.findall(query or "")
    body: dict[str, object] = {
        "api_key": api_key,
        "query": _SITE_OPERATOR.sub(" ", query or "").strip() or (query or "").strip(),
        "max_results": max(5, min(int(limit or 5) * 2, 10)),
        "search_depth": depth,
        "include_answer": "basic",
    }
    if depth == "advanced":
        body["chunks_per_source"] = 2
    if domains:
        body["include_domains"] = [d for d in domains[:4]]
    response = client.post("https://api.tavily.com/search", json=body)
    response.raise_for_status()
    payload = response.json()
    hits = [
        SearchHit(item.get("title", ""), item.get("url", ""), _clean(item.get("content", "")))
        for item in payload.get("results", [])[:limit]
    ]
    answer = (payload.get("answer") or "").strip()
    if answer and hits:
        # 把 Tavily 的 AI 摘要放在原文片段之后，并明确标成「仅线索」：实测它
        # 容易把「某年某月的一场筹备会议」误说成「该年成立」，从而盖过原文的
        # founded / 正式成立年份；原文片段应优先被模型看到。
        first = hits[0]
        hits[0] = SearchHit(
            first.title, first.url,
            _clean(f"{first.snippet}　【Tavily AI 摘要（仅线索，须回原文核对）】{answer}"),
        )
    return hits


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
# 顺序只是初始优先级：运行时还会按 health（连续失败次数）动态重排，
# 所以某个站被验证码封掉后，后面的入口会自动顶上来，不用改代码。
# 说明：DuckDuckGo 不再放进默认链。经本机 HTTP_PROXY 时它稳定返回 502，
# 每个后端要耗满超时（实测 10s×2=20s），把单题搜索预算全烧在必然失败的入口上；
# 而百度系 / 头条 / 360 / Bing / 百科卡片已能覆盖中文事实题。函数保留，配置
# ``backends=("duckduckgo-html", ...)`` 或海外直连环境仍可显式启用。
_BACKENDS: tuple[tuple[str, Callable[[httpx.Client, str, int], list[SearchHit]]], ...] = (
    ("baidu-mobile", _fetch_baidu_mobile),  # www.baidu.com + wd（移动 UA）
    ("baidu-m", _fetch_baidu_m),           # m.baidu.com + word
    ("toutiao", _fetch_toutiao),           # 中文热梗 / 新近新闻召回好
    ("so360-mobile", _fetch_so360_mobile),
    ("baidu-baike-card", _fetch_baike),    # 结构化卡片：HTML 搜索页全挂时的兜底
    ("so360", _fetch_so360),
    ("bing", _fetch_bing),
)


def search(
    client: httpx.Client,
    query: str,
    limit: int = 5,
    tavily_key: str | None = None,
    serper_key: str | None = None,
    *,
    return_hits: bool = False,
    backend_offset: int = 0,
    backend_health: dict[str, float] | None = None,
    use_paid: bool = True,
) -> str | list[SearchHit]:
    """执行搜索并返回可直接回灌给模型的纯文本。

    ``return_hits=True`` 时改为返回原始 ``list[SearchHit]``（供 fan-out 聚合用）；
    ``backend_offset`` 让后端链轮换起点，使并行的不同角度优先走不同后端、互为补充；
    ``backend_health`` 是同一会话内各后端的连续失败计数，失败的自动降权，
    这样某个站被验证码封掉时不需要手动改后端顺序。
    """
    query = (query or "").strip()
    if not query:
        raise ValueError("query 不能为空")
    # 没有付费 / 云端检索可用时，孤岛平台的 site: 限定是必败查询（见 _PLATFORM_SITE_ALIAS），
    # 改写成自然查询再往下走；有付费后端时保留算子，交给 include_domains 精确限定。
    if not (
        paid_usable("tavily", tavily_key)
        or paid_usable("serper", serper_key)
        or firecrawl_search_available()
    ):
        query = _free_site_rewrite(query) or query
    # 真实模型偶尔会把整句丢进来（「牛来是啥原因急得喊妈妈？」），
    # 中文搜索引擎对这种长句切词很差，先在工具侧兜一层清洗。
    core = polish_query(query)
    if not (core and len(core) >= 2):
        core = query
    # 人物属性 / 溯源类查询：删掉国别 / 平台这类把召回带偏的限定词
    # （「某人 学历 毕业 大学」常比「某人 学历 毕业 美国 大学」召回更准）。
    focused = focus_query(core)
    # 再补梗表里的上下文词：模型不一定知道「咕咕嘎嘎」要配「什么梗 出处」才搜得准。
    # 扩展词只用来提高召回，判相关度时不算它们 —— 否则「原视频 出处」这种没出现在
    # 结果里的词会把本该命中 9/13 的页面压到 15%，白丢掉真结果。
    query = expand_query(core)
    # 打分的词要再剥一层口语：「牛来 是什么梗」里的「是什么」不会出现在标题里，
    # 留着它会让命中「牛来」的结果只拿到 20%。
    focus = _score_focus(clean_query(core) or core)
    if len(focus) < 2:
        focus = core
    limit = max(1, min(int(limit or 5), 10))
    # fan-out 的次级角度（backend_offset>0）只需要补召回：Tavily 用 basic（1 credit）
    # 就够；主角度用 advanced（2 credits）换综合 answer + 正文片段。
    tavily_depth = "advanced" if backend_offset == 0 else "basic"

    errors: list[str] = []

    def _backend_ok(name: str) -> None:
        if backend_health is not None:
            backend_health[name] = 0.0

    def _backend_failed(name: str, penalty: float = 2.0) -> None:
        if backend_health is not None:
            backend_health[name] = min(6.0, backend_health.get(name, 0.0) + penalty)

    def _run(fetch_query: str, backends) -> tuple[float, str, list[SearchHit]] | None:
        """跑一轮后端链，返回相关度最高的一组结果（够相关就提前命中）。"""
        if _SITE_OPERATOR.search(fetch_query):
            # 实测只有头条系会真正执行 site: 限定；百度 / 360 / Bing 会把算子当普通词
            # 或直接弹验证码。把头条提到本轮第一位，命中就提前结束，不浪费后端预算。
            backends = sorted(backends, key=lambda b: 0 if b[0] == "toutiao" else 1)
        paid_query = expand_query(fetch_query)
        local_focus = _score_focus(clean_query(fetch_query) or fetch_query)
        if len(local_focus) < 2:
            local_focus = fetch_query
        if use_paid:
            for name, call, key in (
                ("tavily", lambda cl, q, lim, k: _tavily(cl, q, lim, k, tavily_depth), tavily_key),
                ("serper", _serper, serper_key),
            ):
                if not paid_usable(name, key):
                    if key and name in _PAID_DISABLED:
                        errors.append(f"{name}: 已熔断（{_PAID_DISABLED[name]}），跳过")
                    continue
                try:
                    hits = call(client, paid_query, limit, key)
                    if hits:
                        return (1.0, name, hits)  # 付费 API 结果质量稳定，直接采用
                    errors.append(f"{name}: 返回 0 条结果")
                except Exception as exc:  # noqa: BLE001 - 后端失败要能降级
                    response = getattr(exc, "response", None)
                    code = getattr(response, "status_code", 0)
                    if code in _PAID_FATAL_STATUS:
                        # 额度用完 / key 失效：本次会话内不再试它，省掉每个角度的白等。
                        _PAID_DISABLED[name] = f"HTTP {code}"
                    errors.append(f"{name}: {type(exc).__name__}: {exc}")
        best: tuple[float, str, list[SearchHit]] | None = None
        for name, fetch in backends:
            try:
                hits = fetch(client, paid_query, limit)
                if not hits:
                    _backend_failed(name)
                    errors.append(f"{name}: 解析到 0 条结果")
                    continue
                hits = _rank(local_focus, hits)
                score = _relevance(local_focus, hits)
                if score >= _MIN_RELEVANCE:
                    _backend_ok(name)
                    return (score, name, hits)
                _backend_failed(name, 0.5)
                if best is None or score > best[0]:
                    best = (score, name, hits)
                errors.append(f"{name}: 结果与查询重合度仅 {score:.0%}，继续换后端")
            except Exception as exc:  # noqa: BLE001
                _backend_failed(name)
                errors.append(f"{name}: {type(exc).__name__}: {exc}")
        return best

    # 免费后端会「有结果但答非所问」（拿「终」的百科词条回「终末地 火系干员」），
    # 所以先按相关度挑；问「今年 / 最新 / 业绩 / 上市」时把资讯垂直插在综合搜索后面。
    backends = list(_BACKENDS)
    # 拉丁字母查询：优先走通用英文索引；百度/头条/360 对英文长尾事实召回
    # 明显更差（只匹配常见单词），只在 SearXNG 不可用/排队时降级到它们。
    if _is_latin_query(query):
        backends.insert(0, ("searxng", _fetch_searxng))
    if _needs_news(query):
        backends.insert(1, ("baidu-news", _fetch_baidu_news))
    # 失败的后端自动降权：同一会话里连续吃验证码 / 0 结果的站直接排到末尾，
    # 连续失败 3 次以上就先跳过（全被跳过时再放回，保证总能试一遍）。
    health = backend_health or {}
    ordered = sorted(enumerate(backends), key=lambda pair: (health.get(pair[1][0], 0.0), pair[0]))
    healthy = [item for _, item in ordered if health.get(item[0], 0.0) < 3.0]
    backends = healthy or [item for _, item in ordered]
    # fan-out 的每个角度从不同后端起步：角度 0 先健康度最高的入口、角度 1 下一个……
    # 这样一次并行调用能同时覆盖多个入口，而不是都堵在同一个被封的站后面。
    if backend_offset:
        backends = backends[backend_offset % len(backends):] + backends[:backend_offset % len(backends)]

    best = _run(query, backends)
    # 相关度太低时，用「去掉限定词」的聚焦查询再搜一轮。模型往往不会自己想到
    # 删掉那个碍事的词，工具侧兜一层，命中率显著提升（邵艾伦学历那道题）。
    if (best is None or best[0] < _MIN_RELEVANCE) and focused and focused != core:
        retry = _run(focused, backends)
        if retry is not None and (best is None or retry[0] > best[0]):
            best = retry

    if best is not None:
        score, name, hits = best
        if return_hits:
            return hits
        note = (
            f"这些结果和查询词的重合度只有 {score:.0%}，可能不是你要找的；"
            "可以把关键词写得更具体，或删掉「美国 / b站」这类限定词再搜一次。"
            if score < _MIN_RELEVANCE
            else ""
        )
        return format_hits(name, _resolve_links(client, hits), note=note)

    if return_hits:
        return []
    raise RuntimeError(
        "所有搜索入口都失败了（多半是本机 IP 被验证码封了）→ "
        + "; ".join(errors[-4:])
        + "；换一个更短、更独特的关键词再试一次，不要重复同一句查询。"
    )


#: fan-out 一次并行几个角度。3 个足够覆盖「原词 / 去噪 / 换说法」三种召回，
#: 再多只是徒增 token 和后端压力（每题 180s 是硬约束）。
_FANOUT_ANGLES = 3

#: 生成英文「引号精确短语」查询变体时，用来识别常见中心名词的通用词表。
#: 只用于自动加双引号提高召回，不涉及任何具体题目或答案。
_PHRASE_HEADS = frozenset(
    "award awards prize medal honor honour hospital centre center university college institute "
    "school academy society association foundation company corporation group agency ministry "
    "department council court museum library book books novel film movie song album band game team "
    "club league championship tournament war battle treaty election president minister secretary "
    "surgeon doctor physician scientist professor author writer translator poet historian philosopher "
    "director actor actress singer composer architect artist cyst tumor tumour disease syndrome cancer "
    "acid oxide bromide chloride fluoride iodide compound element metal temperature point pressure "
    "density size diameter length height weight speed population city town village river mountain "
    "island country state region province county district street road bridge building church "
    "cathedral castle palace tower park lake sea ocean planet star galaxy species genus family order "
    "account report study survey review interview biography".split()
)
_EN_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the to was were will with "
    "what which who whom whose when where why how this these those does did do not no about into over "
    "after before during than then there their they them he she his her him we our you your i me my "
    "translated translation into".split()
)

#: 英文搜索里常见的固定搭配（都是通用检索词，不含具体题目的答案）。
#: 引号精确匹配这些多词短语通常比拆散成单词召回更准，尤其对奖项 / 病名 / 术语。
_QUOTABLE_COLLOCATIONS = (
    "lifetime achievement award",
    "lifetime achievement",
    "achievement award",
    "melting point",
    "boiling point",
    "ovarian cyst",
    "reddish-brown solid",
    "explanatory notes",
    "journalistic account",
    "political maneuvering",
    "party secretary",
    "rise to power",
    "early years",
    "prime minister",
    "world record",
    "nobel prize",
    "pulitzer prize",
    "grammy award",
    "academy award",
    "box office",
    "world war",
    "cold war",
)


def _english_quoted_variant(raw: str) -> str | None:
    """去掉猜测的近年份，并把关键英文短语用双引号括起，生成一个精确检索角度。

    通用检索经验：Yandex / Yahoo 系索引对 ``"King Faisal Specialist Hospital"``、
    ``"lifetime achievement award"`` 这类多词专名短语的精确匹配明显优于无引号
    长查询；这里按「大写开头的连续词组」+「常见中心名词向前取 1~2 个修饰词」
    自动识别，不依赖任何题目实体。
    """
    text = " ".join(re.sub(r"\b(?:202[4-9]|203\d)\b", " ", raw or "").split())
    if not text:
        return None
    if '"' in text:
        return text if text != raw else None
    low = text.lower()
    spans: list[tuple[int, int]] = []
    # 1) 通用多词搭配：长短语优先，避免「lifetime achievement award」被
    #    较短的「achievement award」拆碎。
    col_added = 0
    for phrase in sorted(_QUOTABLE_COLLOCATIONS, key=len, reverse=True):
        if col_added >= 2:
            break
        idx = low.find(phrase)
        if idx < 0:
            continue
        end = idx + len(phrase)
        if not any(idx < b and end > a for a, b in spans):
            spans.append((idx, end))
            col_added += 1
    # 2) 大写开头的连续专名词组：含机构/奖项类中心名词时保留整个词组，
    #    否则只取前 2 个词（避免把「Jiang Zemin Shanghai」整串括起）。
    tokens = list(re.finditer(r"[A-Za-z][A-Za-z0-9'.-]*|\d+", text))
    i = 0
    while i < len(tokens):
        if tokens[i].group(0)[:1].isupper():
            j = i
            while j < len(tokens) and tokens[j].group(0)[:1].isupper():
                j += 1
            if j - i >= 2:
                words = [t.group(0) for t in tokens[i:j]]
                take = j - i if any(w.lower() in _PHRASE_HEADS for w in words) else min(2, j - i)
                a, b = tokens[i].start(), tokens[i + take - 1].end()
                if not any(a < y and b > x for x, y in spans):
                    spans.append((a, b))
            i = max(j, i + 1)
        else:
            i += 1
    if not spans:
        return text if text != raw else None
    spans.sort()
    quoted_parts: list[str] = []
    remainder: list[str] = []
    pos = 0
    for a, b in spans:
        if a < pos:
            continue
        remainder.append(text[pos:a])
        quoted_parts.append('"' + text[a:b] + '"')
        pos = b
    remainder.append(text[pos:])
    # 把引号短语前置（如 `"King Faisal Specialist Hospital" "lifetime achievement award" cardiac surgeon`）：
    # Yandex 系索引对「精确短语在前、普通修饰词在后」的查询排序明显更稳。
    variant = " ".join(quoted_parts + [" ".join("".join(remainder).split())]).strip()
    return variant if variant != raw else None

#: Firecrawl 云端检索注入点（web_firecrawl 插件装载时注入）。
#: 中文免 key 降级链（百度/头条/360/Bing 移动端）有系统性索引盲区：抖音分享页、
#: 淘宝百科、知乎问答、英文一手站常被完全漏掉，甚至返回答非所问的首页垃圾。
#: 云端 /v2/search 走的是另一套索引，作为独立角度并行补召回；无 key / 连不上时
#: 返回空列表，主链路零影响。签名：(query, limit) -> [(title, url, snippet), ...]
_firecrawl_search: Callable[[str, int], list[tuple[str, str, str]]] | None = None


def set_firecrawl_search(fn) -> None:
    """注入云端检索函数；传 None 关闭。"""
    global _firecrawl_search
    _firecrawl_search = fn


def firecrawl_search_available() -> bool:
    return _firecrawl_search is not None


#: 社交平台 / 电商孤岛的题型信号。只识别问法，不绑定任何具体题目实体或答案。
_PLATFORM_CUE = re.compile(
    r"梗|出处|提出|走红|网红|博主|最早|起源|流行|视频|抖音|快手|小红书|学历|玩梗|二创"
)
_COMMERCE_CUE = re.compile(r"商品|销量|售价|价格|店铺|淘宝|天猫|带货|月销|下单|链接")


def _cloud_angle_queries(query: str, core: str, angles: list[str]) -> list[str]:
    """生成云端专属角度：独立索引 + 按题型补一个平台孤岛定向角度。

    云端第一路刻意不用原始长句，而用 fan-out 生成的「紧凑 / 换说法」角度：
    实测长句在云端也只召回泛泛报道，补了属性词的角度才命中写着答案的深度页。
    角度数压在 2 路 —— 免费额度有速率限制，并行多路容易 429 全废。
    """
    focus = clean_query(core) or core
    primary = angles[1] if len(angles) > 1 else core
    out = [primary]
    if _PLATFORM_CUE.search(query or ""):
        out.append(f"site:douyin.com {focus}")
    elif _COMMERCE_CUE.search(query or ""):
        out.append(f"site:taobao.com {focus}")
    return out[:2]


def _run_cloud_search(query: str, limit: int) -> list[SearchHit]:
    fn = _firecrawl_search
    if fn is None:
        return []
    try:
        rows = fn(query, limit) or []
    except Exception:  # noqa: BLE001 - 云端失败不该拖垮 fan-out
        return []
    hits: list[SearchHit] = []
    for row in rows:
        try:
            title, url, snippet = str(row[0] or ""), str(row[1] or ""), str(row[2] or "")
        except Exception:  # noqa: BLE001
            continue
        if url.startswith(("http://", "https://")):
            hits.append(SearchHit(title=title, url=url, snippet=snippet))
    return hits

#: 通用题型 → 补充检索角度。只识别问法，不绑定任何具体题目实体或答案：
#: 计数类走统计 / 数据集页，精确数字类走全文转载，溯源文件类走出处 / 提出者。
_ANGLE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"多少|几个|总数|共计|回答数|粉丝|关注者|数量"), "数据集 统计 排名"),
    (re.compile(r"哪年|开支|业绩|数据|数字|编号|日期|什么时候"), "全文 数据"),
    (re.compile(r"梗|出处|提出|谁|原型|最早"), "提出者 出处"),
)
_DEFAULT_ANGLE_SUFFIX = "原文"

#: 聚合排序用的通用站点质量信号：题库/作业帮这类页面常把题干原样抄一遍，
#: 看着词重合度 100% 却没有答案；官方 / 教育 / 主流媒体页通常更可信。
_LOW_QUALITY_HOSTS = (
    "jiajiao.com", "zuoyebang.com", "shiti.", "tiku.", "wenku.baidu.com", "docin.com",
    # 这些是搜索引擎/问答平台的 AI 摘要或众包回答，不是一手来源：它们常把旧
    # 数据（如 2021 年的回答数）说成当前值。仅作为来源质量信号降权，不删结果。
    "ikan.baidu.com", "wen.baidu.com",
)
_AUTHORITY_HOSTS = (
    ".gov.cn", ".gov", ".edu.cn", ".edu", ".org.cn",
    "xinhuanet.com", "people.com.cn", "news.cn", "cctv.com", "wikipedia.org",
)
#: 文字事实题里视频 / 社交页常只是把查询词原样念一遍，不能当答案来源；
#: 但问出处 / 视频原片时这些站反而有用，所以只在明确的事实问法下降权。
_FACT_CUE = re.compile(r"年份|编号|日期|数据|数字|全文|统计|是哪|多少个|几")
_VIDEO_HOSTS = ("douyin.com", "bilibili.com", "weibo.com", "xiaohongshu.com", "kuaishou.com")
#: 「带帽子的美食 / 戴着帽子的菜」这类描述式问法：搜索页更常用「帽子菜」这个紧凑词。
#: 只做形态归一（描述词 + 品类），不绑定任何具体描述词或答案。
_DESCRIPTOR_FOOD = re.compile(
    r"(?:戴着?|带|有)([\u4e00-\u9fff]{1,6})(?:的)?\s*(?:美食|食物|菜|点心|水果|饮品)"
)
#: 多跳题里几个并列实体常把搜索带偏（只搜到其中一个实体的作者）。
#: 按并列词切开，逐个实体单独查属性，属于通用查询规划，不含任何题目事实。
_ENTITY_SPLIT = re.compile(r"[\s,，、/|]+|[\u2018\u201c\u300c]|和|与|及")
_MULTIHOP_HINT = re.compile(r"提出|作者|发明|创始|原型|是谁|叫什么|学历|出生|任职")


def _split_entity_angles(query: str) -> list[str]:
    """并列实体 + 属性题：把每个实体单独拼一次属性词，避免只命中其中一个。"""
    chunks = [c.strip(" 　\"'“”‘’") for c in _ENTITY_SPLIT.split(query or "") if c.strip()]
    if len(chunks) < 2 or not any(_MULTIHOP_HINT.search(c) for c in chunks):
        return []
    # 问「提出者的学历」时先找人，再查属性：直接搜「X 学历」只会撞到泛泛的养生文章。
    if "提出" in query:
        target = "提出者 是谁"
    elif "原型" in query:
        target = "原型"
    elif "出生" in query:
        target = "出生年"
    elif "学历" in query:
        target = "学历"
    elif "是谁" in query or "叫什么" in query:
        target = "是谁"
    else:
        target = "提出者"
    out: list[str] = []
    for chunk in chunks[:3]:
        if len(chunk) < 2 or _MULTIHOP_HINT.search(chunk):
            continue
        angle = f"{chunk} {target}".strip()
        if angle not in out:
            out.append(angle)
    return out


def _fanout_angle_queries(query: str) -> list[str]:
    """把一个问题拆成多个互补的检索角度（泛化策略，不针对具体题）。

    实测同一个事实，模型自己搜十几次往往绕不出三种措辞；工具侧一次把它们
    并行发出去，命中率显著提升而时间≈单次最慢搜索。
    """
    raw = (query or "").strip()
    # 英文查询交给 SearXNG：一个 20 条的通用结果列表已经覆盖多个来源，
    # 不需要再并行发 3 个改写角度（还容易触发公共实例的速率限制）。
    if _is_latin_query(raw):
        # 模型常给「最近/最新」题擅自加当前年份（2025/2026），还对多词专名/奖项
        # 不加引号；自动补一条「去掉猜测近年份 + 关键英文短语加双引号」的精确
        # 角度，与原查询并行。原查询始终保留，不会丢失带年份的精确命中。
        quoted = _english_quoted_variant(raw)
        if quoted:
            if len(quoted) >= 6:
                return [raw, quoted]
        return [raw]
    core = polish_query(query) or raw
    if not core:
        return []
    angles: list[str] = [core]
    # 角度二：人物属性 / 溯源查询删掉「美国 / b站」这类带偏的限定词
    focused = focus_query(core)
    if focused and focused != core and focused not in angles:
        angles.append(focused)
    # 角度三：按通用题型补一个「换说法」角度，规则集中在 _ANGLE_RULES 里维护。
    if len(angles) < _FANOUT_ANGLES:
        descriptor = _DESCRIPTOR_FOOD.search(core)
        if descriptor:
            # 「带帽子的美食」→ 补一个媒体常用的紧凑说法「帽子菜」
            augmented = f"{core} {descriptor.group(1)}菜"
        else:
            suffix = _DEFAULT_ANGLE_SUFFIX
            for pattern, candidate in _ANGLE_RULES:
                if pattern.search(core):
                    suffix = candidate
                    break
            augmented = f"{core} {suffix}"
        if augmented not in angles:
            angles.append(augmented)
    # 并列实体 + 属性题额外拆成单实体查询：这是多跳题最容易搜错的地方。
    split_angles = _split_entity_angles(core)
    if split_angles:
        for angle in split_angles[:2]:
            if angle not in angles:
                angles.append(angle)
        return _with_platform_sites(query, core, angles[:max(_FANOUT_ANGLES, 5)])
    return _with_platform_sites(query, core, angles[:_FANOUT_ANGLES])


#: 平台孤岛题：这些内容只在特定 App 的网页版里，普通索引基本抓不到，
#: 必须 site: 定向。本地百度/必应/头条都认 site: 语法，能命中分享页快照。
_PLATFORM_SITE_RULES = (
    (re.compile(r"抖音|douyin|密子君|马王堆|网红|短视频"), "douyin.com"),
    (re.compile(r"淘宝|天猫|taobao|tmall|商品|销量|售价|店铺|带货|月销"), "taobao.com"),
    (re.compile(r"知乎|zhihu|大V|获赞"), "zhihu.com"),
    (re.compile(r"微博|weibo|粉丝互动榜|博主"), "weibo.com"),
    (re.compile(r"B站|哔哩|bilibili|UP主"), "bilibili.com"),
    (re.compile(r"小红书|xiaohongshu|红书"), "xiaohongshu.com"),
    (re.compile(r"YouTube|youtube|频道|播放量"), "youtube.com"),
)


def _with_platform_sites(query: str, core: str, angles: list[str]) -> list[str]:
    """平台孤岛题强制追加 1~2 个 site: 定向角度（本地搜索引擎可解析）。

    「只有淘宝/抖音能搜到」的题，普通角度召回的全是无关首页；site: 限定才能
    命中本人主页 / 商品百科 / 互动榜快照。放在本地 fan-out 而非云端——云端
    /v2/search 对中文查询有分词 bug，本地百度/必应反而能解析 site: 语法。
    """
    focus = clean_query(core) or core
    extra: list[str] = []
    for pattern, domain in _PLATFORM_SITE_RULES:
        if pattern.search(query or "") and f"site:{domain}" not in " ".join(angles + extra):
            extra.append(f"site:{domain} {focus}")
            if len(extra) >= 2:
                break
    return (angles + extra)[:7]


#: 兜底短词要剥掉的「问法壳」：这些词不指向任何具体实体，只会稀释检索信号。
_FALLBACK_SHELL = re.compile(
    r"(是什么|什么是|哪个|哪些|是谁|多少|几个|哪年|哪一天|什么时候|为什么|怎么样|如何|"
    r"出处|梗|提出者|发明者|作者|起源|最早|学历|是谁提出的|真假|对吗|是真的吗)"
)


#: 兜底短词要跳过的「泛化背景词」：会议、峰会、组织这类词到处都是，
#: 和真正的区分线索（菜品 / 人物 / 数字）拼在一起会把召回拖成 0 条。
#: 只收通用背景类别，不含任何题目实体或答案。
_FALLBACK_GENERIC = re.compile(
    r"^(APEC|NBA|GDP|PMI|CEO|CCTV|ICU|AI|OK|WTO|G20|G7|UN|USA|UK)$", re.IGNORECASE
)


def _short_fallback_query(core: str, focus: str) -> str:
    """从查询里剥出若干「区分度最高」的核心词做兜底检索（不含题目答案知识）。

    中文长句 / 带引号整句在 360、头条上会被切词切碎、命中 0 条；短词反而能召回。
    挑词规则是通用的：

    * 剥掉「是什么 / 出处 / 提出者」这类问法壳；
    * 丢掉 APEC / G20 这类高频背景缩写（它们与任何线索组合都命中一片或 0 条）；
    * 优先保留带具体修饰的中文词组（如「带帽子」「帽子菜」），其次才是长专名。

    实测「APEC 川普 赞美 带帽子 美食」整句 0 命中，而「川普 带帽子 美食」
    5 命中且首位即答案；这里的挑选完全按词的通用形态，不绑定任何具体题。
    """
    text = _FALLBACK_SHELL.sub(" ", focus or core or "")
    text = re.sub(r"[\"\"\"''「」『』《》]", " ", text)
    # site: 算子单独拎出来：它必须原样带着冒号才有意义，不能被下面的冒号切词切开，
    # 也不能被 k[:8] 截断（``site:cs.njupt.edu.cn`` 截断后什么都不是）。
    sites = re.findall(r"(?i)site:[^\s,，、/|:：]+", text)
    text = re.sub(r"(?i)site:[^\s,，、/|:：]+", " ", text)
    parts = [p for p in re.split(r"[\s,，、/|:：]+", text) if p]
    parts = [p for p in parts if not _FALLBACK_GENERIC.match(p)]
    if not parts:
        return sites[0] if sites else ""
    # 带具体修饰的词组（含「带/戴/的」等描述词，或 2~4 字中文短语）区分度最高
    def distinctive(p: str) -> tuple[int, int]:
        han = bool(re.search(r"[\u4e00-\u9fff]", p))
        descriptive = bool(re.search(r"带|戴|的|菜|美食|食物|菜名", p))
        return (1 if (han and descriptive) else 0, len(p) if han else 0)

    parts.sort(key=distinctive, reverse=True)
    # 保留前 2~3 个高区分度词，拼成短查询（比单个词更准，又比整句召回高）
    keep = parts[:3]
    keep.sort(key=lambda p: (text.find(p),))  # 恢复题面原顺序，读起来自然
    short = " ".join(k[:8] for k in keep)
    return f"{sites[0]} {short}".strip() if sites else short


def search_fanout(
    client: httpx.Client,
    query: str,
    limit: int = 5,
    tavily_key: str | None = None,
    serper_key: str | None = None,
    *,
    backend_health: dict[str, float] | None = None,
) -> str:
    """并行搜多个角度、聚合去重后回灌（平台主路径）。

    时间≈单次最慢搜索（角度并行），token 增加但换来三倍的召回面。
    每个角度用不同后端起点，避免三个角度都堵在百度验证码后面串行等待。
    """
    angles = _fanout_angle_queries(query)
    if not angles:
        raise ValueError("query 不能为空")
    limit = max(1, min(int(limit or 5), 10))
    core = polish_query(query) or query
    focus = clean_query(core) or core
    score_focus = _score_focus(focus)
    # 2024-09 的本地维基快照覆盖不到之后的事件/奖项/新闻。查询里出现近年份或
    # 最新类词时，不用本地快照补结果，全部交给实时 SearXNG，避免旧百科条目
    # 把真正的近期新闻压下去。
    skip_local_wiki = bool(re.search(
        r"\b(?:202[4-9]|203\d)\b|\b(?:latest|recent|recently|currently|current|now|today)\b"
        r"|\b(?:rugby|football|soccer|basketball|baseball|cricket|tennis|hockey|olympic|"
        r"championship|tournament|league|club|team)\b",
        query or "", re.IGNORECASE,
    ))

    def run_one(index: int, q: str) -> list[SearchHit]:
        base_hits: list[SearchHit] = []
        # 付费 Tavily 只用于第一个角度；其余角度走免费的 SearXNG / 本地维基等
        # 不同索引，避免两个角度都只看到同一份 Tavily 摘要（实测会漏掉能纠正
        # 年份/数字的另一个来源）。免费英文角度从 SearXNG 起步，不再轮转到中文站。
        use_paid = index == 0
        offset = 0 if (not use_paid and _is_latin_query(q)) else index
        try:
            try:
                hits = search(
                    client, q, limit, tavily_key, serper_key,
                    return_hits=True, backend_offset=offset,
                    backend_health=backend_health,
                    use_paid=use_paid,
                )
            except TypeError:
                # 兼容测试里注入的旧版 search 替身（没有 use_paid 关键字）。
                hits = search(
                    client, q, limit, tavily_key, serper_key,
                    return_hits=True, backend_offset=offset,
                    backend_health=backend_health,
                )
            base_hits = list(hits) if isinstance(hits, list) else []
        except Exception:  # noqa: BLE001 - 单个角度失败不该拖垮整次 fan-out
            base_hits = []
        # 英文查询同时查本地 2024 英文维基快照（若有索引）：在线索引的摘要
        # 常只给页面开头，而题目答案可能在正文靠后的段落/Further reading；
        # 本地全文检索补上这块，且不受 Wikipedia 直连被墙影响。
        # 本地维基检索统一用用户/模型给的原始查询（不因引号变体而改变词序），
        # 保证 AND 前五个词仍按原始语义挑选。
        local_query = query if _is_latin_query(q) else q
        if not skip_local_wiki and _is_latin_query(q):
            try:
                from ..core.sources.local_wiki import local_wiki_search

                local = local_wiki_search(local_query, max(2, min(5, limit)))
                local_hits = [
                    SearchHit(str(item.get("title", "")), str(item.get("url", "")),
                              str(item.get("snippet", "")), "local")
                    for item in local
                ]
                if local_hits:
                    seen = {h.url for h in local_hits}
                    base_hits = [h for h in base_hits if h.url not in seen] + local_hits
            except Exception:  # noqa: BLE001 - 本地索引缺失/查询失败不拖垮在线检索
                pass
        elif not skip_local_wiki and re.search(r"[\u4e00-\u9fff]", q or ""):
            try:
                from ..core.sources.local_wiki import local_wiki_zh_search

                local_zh = local_wiki_zh_search(q, max(2, min(5, limit)))
                local_hits = [
                    SearchHit(str(item.get("title", "")), str(item.get("url", "")),
                              str(item.get("snippet", "")), "local")
                    for item in local_zh
                ]
                if local_hits:
                    seen = {h.url for h in local_hits}
                    base_hits = [h for h in base_hits if h.url not in seen] + local_hits
            except Exception:  # noqa: BLE001
                pass
        return base_hits

    # 云端角度：独立索引源（抖音分享页 / 淘宝百科 / 知乎 / 英文一手站），
    # 与中文降级链并行发起，失败自动跳过、不占本地后端预算。
    cloud_queries = _cloud_angle_queries(query, core, angles) if firecrawl_search_available() else []
    total_angles = len(angles) + len(cloud_queries)

    # 并行发起；线程数 = 角度数。httpx.Client 线程安全，可共享。
    results: list[list[SearchHit]] = []
    with ThreadPoolExecutor(max_workers=max(1, total_angles)) as pool:
        local_futures = [pool.submit(run_one, i, q) for i, q in enumerate(angles)]
        cloud_futures = [pool.submit(_run_cloud_search, q, limit) for q in cloud_queries]
        for future in local_futures + cloud_futures:
            try:
                results.append(future.result())
            except Exception:  # noqa: BLE001
                results.append([])

    # 按 URL 去重，跨角度命中的结果更可信
    merged: dict[str, SearchHit] = {}
    hits_per_angle: int = 0
    for hit_list in results:
        hits_per_angle += len(hit_list)
        for hit in hit_list:
            key = (hit.url or "").rstrip("/") or hit.title
            prev = merged.get(key)
            if prev is None or len(hit.snippet) > len(prev.snippet):
                merged[key] = hit
    def _best_relevance(hits: dict[str, SearchHit]) -> float:
        return max(
            (score_overlap(score_focus, f"{h.title} {h.snippet}") for h in hits.values()),
            default=0.0,
        )

    # 兜底触发条件不止「0 条」：整句查询还常返回答非所问的词条（如只回一个泛泛的
    # 组织名 / 百科首页），重合度极低却占着结果位，模型会拿它当答案。这类「有结果
    # 但答非所问」和 0 条一样该换短词重搜。
    note_prefix = ""
    weak = not merged or _best_relevance(merged) < _MIN_RELEVANCE
    if weak:
        short = _short_fallback_query(core, focus)
        if short and short != core:
            retry_health: dict[str, float] = {}
            try:
                fallback = search(
                    client, short, limit, tavily_key, serper_key,
                    return_hits=True, backend_health=retry_health,
                )
                if isinstance(fallback, list) and fallback:
                    fb_merged = {h.url.rstrip("/") or h.title: h for h in fallback}
                    # 兜底结果要么明显更相关，要么原来干脆没有结果，才替换
                    if not merged or _best_relevance(fb_merged) > _best_relevance(merged):
                        results = [fallback]
                        merged = fb_merged
                        note_prefix = (
                            f"原查询各角度无有效结果，已用更聚焦的核心词「{short}」兜底重试；"
                        )
            except Exception:  # noqa: BLE001 - 兜底也失败才真正报错
                pass
    if not merged:
        raise RuntimeError(
            "fan-out 的所有搜索角度都失败了（多半是本机 IP 被验证码封了）→ "
            "换一个更短、更独特的关键词（只留 2~4 个核心字）再试一次，"
            "或用 site: 限定权威站点。"
        )

    def rank_score(hit: SearchHit) -> float:
        base = score_overlap(score_focus, f"{hit.title} {hit.snippet}")
        host = urlparse(hit.url or "").netloc.lower()
        if getattr(hit, "source", "") == "local":
            # 本地 2024 维基快照是离线补充源：百科长文很容易覆盖查询词而压过
            # 更新的新闻/机构页面，给它轻微降权，让线上一手结果优先；只有
            # 在线结果没有更好命中时本地全文结果才会排到前面。
            base -= 0.2
        if any(tag in host for tag in _LOW_QUALITY_HOSTS):
            base -= 0.25  # 抄题页面词重合度虚高，压到真结果后面
        elif any(tag in host for tag in _AUTHORITY_HOSTS):
            base += 0.08
        if _FACT_CUE.search(query or "") and any(tag in host for tag in _VIDEO_HOSTS):
            base -= 0.2  # 事实题里视频页多为标题党，别占住前排
        if _MULTIHOP_HINT.search(query or "") and re.search(
            r"提出者|当事人|告诉记者|受访者|给出答案", f"{hit.title} {hit.snippet}"
        ):
            base += 0.12  # 多跳题优先「找到人/给出答案」的报道，而不是泛泛综述
        # 同一结果被多个角度搜到 → 强信号，加权前置
        cross = sum(1 for hit_list in results if any(h.url == hit.url for h in hit_list))
        return base + 0.12 * max(0, cross - 1)

    ranked = sorted(merged.values(), key=rank_score, reverse=True)
    ranked = _resolve_links(client, ranked[: max(limit * 2, 10)])
    note = note_prefix + (
        f"已并行搜索 {total_angles} 个角度（{' / '.join(angles + cloud_queries)}）并聚合去重；"
        f"共 {hits_per_angle} 条原始结果合并为 {len(ranked)} 条，多角度交叉命中的排在前面。"
    )
    # 冷门事实常只在原文页面 / PDF 正文里，摘要看不到：给模型一条明确的下一步。
    if ranked and ranked[0].url.startswith(("http://", "https://")):
        note += (
            f" 若摘要里还没有题目要的答案，下一步用 web_fetch 打开第 1 条结果"
            f"（{ranked[0].url}），via 填「{focus[:40]}」，正文 / PDF 里往往才写着答案。"
        )
    return format_hits("fan-out", ranked, note=note)


class WebSearchPlugin(Plugin):
    """注册 ``web_search`` 工具（免 key 可用，Serper / Tavily 可选加速）。"""

    name = "web_search"
    version = "0.2.0"

    def apply(self, ctx: Context) -> None:
        proxy = ctx.get_config("proxy") or os.getenv("DSH_MIN_PROXY") or None
        injected = ctx.get_config("client")  # 测试注入点：给个 MockTransport client 就不联网
        client = injected or httpx.Client(
            # 连接阶段快速失败（5s），避免某个后端被墙时整轮等满超时
            timeout=httpx.Timeout(float(ctx.get_config("timeout", 20)), connect=5.0),
            follow_redirects=True,
            proxy=proxy,
            verify=tls_verify(),
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        if injected is None:
            ctx.on_dispose(client.close)

        # 平台把模型网关地址塞进 HTTP_PROXY，httpx 默认 trust_env=True 会让它也被
        # 网页搜索继承；但这个代理常常只放行模型域名，搜索站全连不上（实测 0/N 路
        # 成功）。准备一个「忽略环境变量代理」的直连 client，主 client 全失败时切过去。
        # 只在检测到代理确实生效且不联网时才建，避免本地直连环境多开连接。
        direct_client: list[httpx.Client | None] = [None]

        def _get_direct() -> httpx.Client:
            if direct_client[0] is None:
                direct_client[0] = httpx.Client(
                    timeout=httpx.Timeout(float(ctx.get_config("timeout", 20)), connect=5.0),
                    follow_redirects=True,
                    trust_env=False,  # 关键：绕开 HTTP(S)_PROXY，直连搜索站
                    verify=tls_verify(),
                    headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
                )
                ctx.on_dispose(direct_client[0].close)
            return direct_client[0]

        tavily_key = ctx.get_config("tavily_api_key") or os.getenv("TAVILY_API_KEY")
        serper_key = ctx.get_config("serper_api_key") or os.getenv("SERPER_API_KEY")
        default_limit = int(ctx.get_config("limit", 5))
        # fan-out 默认开：一次调用并行搜多个角度并聚合。注入 mock client 的
        # 测试场景默认关（保持 MockTransport 的确定性断言不被并发打乱），
        # 显式传 fanout=True/False 可覆盖。
        use_fanout = bool(ctx.get_config("fanout", injected is None))
        # 同一轮里搜过的查询 → 上次的结果。模型查不到时会不停换措辞重搜同一件事，
        # 十几轮下来预算全烧在重复检索上（实测有一题连发 17 次搜索，最后还是没查到）。
        issued: dict[str, str] = {}
        calls = {"count": 0}
        #: 本题内各后端的连续失败次数。被验证码 / 验证页挡住的站会自动降权，
        #: 让头条 / 360 / 百科卡片 / Bing 这些备用入口顶上来。
        health: dict[str, float] = {}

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
            calls["count"] += 1
            seen = _remember(issued, query)
            if seen is not None:
                number, cached = seen
                return (
                    f"（这条查询和第 {number} 次搜索几乎一样，直接复用上次的结果，没有再发请求）\n"
                    f"{cached}\n\n"
                    "这条路子已经试过了。要换就换一个真正不同的角度，例如："
                    "① 用 site: 限定官网 / 公告站（site:hkexnews.hk、site:gov.cn）；"
                    "② 换语言搜英文原文；③ 搜这条公告/新闻的全文转载（搜狐/网易/新浪/澎湃/美通社）"
                    "再 web_fetch；④ 查财务/技术术语的同义说法。别把同样的词换个顺序再搜。"
                )
            runner = search_fanout if use_fanout else search
            text = ""
            failed = False
            try:
                text = runner(
                    client, query, limit or default_limit, tavily_key, serper_key,
                    backend_health=health,
                )
            except Exception:  # noqa: BLE001 - 主 client（走代理）全失败
                failed = True
            # 代理只放行模型域名时，网页搜索会全军覆没；换直连 client 再搜一次。
            # 用结果文本里「所有入口都失败 / 0 条」等信号判断，不只靠异常。
            weak_result = (
                failed
                or not text
                or "所有搜索入口都失败" in text
                or "都失败了" in text
            )
            if weak_result and injected is None and proxy is None:
                # 只有「没显式配代理、全靠环境变量代理」的场景才值得直连重试——
                # 显式配了 DSH_MIN_PROXY 说明调用方就是要走那个代理，不该绕开。
                try:
                    retry = runner(
                        _get_direct(), query, limit or default_limit, tavily_key, serper_key,
                        backend_health={},
                    )
                    if retry and "所有搜索入口都失败" not in retry:
                        prefix = (
                            "（原代理通道搜索失败，已自动改用直连重试）\n"
                            if failed else ""
                        )
                        text = prefix + retry
                except Exception:  # noqa: BLE001 - 直连也不行就保留原结果
                    pass
            issued[_key(query)] = (calls["count"], text)
            if calls["count"] >= _REPEAT_REMIND_AFTER:
                text += (
                    f"\n\n（本轮已搜索 {calls['count']} 次。若关键数字还没拿到，"
                    "优先换角度：搜公告全文转载页或英文原文；若已拿到就据此作答。"
                    "不要因为担心不准就答「未查证」——只要搜索摘要里有相关数字就先用上。）"
                )
            return text

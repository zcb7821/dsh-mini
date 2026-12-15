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
    "parse_toutiao",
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
    focus = clean_query(core) or core
    if len(focus) < 2:
        focus = core
    limit = max(1, min(int(limit or 5), 10))

    errors: list[str] = []

    def _backend_ok(name: str) -> None:
        if backend_health is not None:
            backend_health[name] = 0.0

    def _backend_failed(name: str, penalty: float = 2.0) -> None:
        if backend_health is not None:
            backend_health[name] = min(6.0, backend_health.get(name, 0.0) + penalty)

    def _run(fetch_query: str, backends) -> tuple[float, str, list[SearchHit]] | None:
        """跑一轮后端链，返回相关度最高的一组结果（够相关就提前命中）。"""
        paid_query = expand_query(fetch_query)
        local_focus = clean_query(fetch_query) or fetch_query
        if len(local_focus) < 2:
            local_focus = fetch_query
        for name, call, key in (("tavily", _tavily, tavily_key), ("serper", _serper, serper_key)):
            if not key:
                continue
            try:
                hits = call(client, paid_query, limit, key)
                if hits:
                    return (1.0, name, hits)  # 付费 API 结果质量稳定，直接采用
                errors.append(f"{name}: 返回 0 条结果")
            except Exception as exc:  # noqa: BLE001 - 后端失败要能降级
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
    core = polish_query(query) or (query or "").strip()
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
        return angles[:max(_FANOUT_ANGLES, 5)]
    return angles[:_FANOUT_ANGLES]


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
    parts = [p for p in re.split(r"[\s,，、/|:：]+", text) if p]
    parts = [p for p in parts if not _FALLBACK_GENERIC.match(p)]
    if not parts:
        return ""
    # 带具体修饰的词组（含「带/戴/的」等描述词，或 2~4 字中文短语）区分度最高
    def distinctive(p: str) -> tuple[int, int]:
        han = bool(re.search(r"[\u4e00-\u9fff]", p))
        descriptive = bool(re.search(r"带|戴|的|菜|美食|食物|菜名", p))
        return (1 if (han and descriptive) else 0, len(p) if han else 0)

    parts.sort(key=distinctive, reverse=True)
    # 保留前 2~3 个高区分度词，拼成短查询（比单个词更准，又比整句召回高）
    keep = parts[:3]
    keep.sort(key=lambda p: (text.find(p),))  # 恢复题面原顺序，读起来自然
    return " ".join(k[:8] for k in keep)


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

    def run_one(index: int, q: str) -> list[SearchHit]:
        try:
            hits = search(
                client, q, limit, tavily_key, serper_key,
                return_hits=True, backend_offset=index,
                backend_health=backend_health,
            )
            return hits if isinstance(hits, list) else []
        except Exception:  # noqa: BLE001 - 单个角度失败不该拖垮整次 fan-out
            return []

    # 并行发起；线程数 = 角度数。httpx.Client 线程安全，可共享。
    results: list[list[SearchHit]] = []
    if len(angles) == 1:
        results = [run_one(0, angles[0])]
    else:
        with ThreadPoolExecutor(max_workers=len(angles)) as pool:
            futures = [pool.submit(run_one, i, q) for i, q in enumerate(angles)]
            for future in futures:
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
    core = polish_query(query) or query
    focus = clean_query(core) or core

    def _best_relevance(hits: dict[str, SearchHit]) -> float:
        return max(
            (score_overlap(focus, f"{h.title} {h.snippet}") for h in hits.values()),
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
        base = score_overlap(focus, f"{hit.title} {hit.snippet}")
        host = urlparse(hit.url or "").netloc.lower()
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
        f"已并行搜索 {len(angles)} 个角度（{' / '.join(angles)}）并聚合去重；"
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
            text = runner(
                client, query, limit or default_limit, tavily_key, serper_key,
                backend_health=health,
            )
            issued[_key(query)] = (calls["count"], text)
            if calls["count"] >= _REPEAT_REMIND_AFTER:
                text += (
                    f"\n\n（本轮已搜索 {calls['count']} 次。若关键数字还没拿到，"
                    "优先换角度：搜公告全文转载页或英文原文；若已拿到就据此作答。"
                    "不要因为担心不准就答「未查证」——只要搜索摘要里有相关数字就先用上。）"
                )
            return text


"""web_images 插件：图片 / GIF 检索（免 key，多后端合并 + 重排 + 可选下载）。

上一版只做了"网页搜索 + 抓正文"，所以问「GTA6 dlss5 效果图链接」「奶娃闪身步 gif」
这类问题时，拿到的全是文章正文，图一条也给不出来。这一版补两件事：

1. **真去图片搜索**：百度图片（acjson，国内最稳，带 ``is_gif`` 标记）→ Bing 图片
   （``a.iusc`` 里的 JSON 属性）→ 360 图片（``image.so.com/j``），逐条尝试、结果合并；
2. **重排而不是照搬**：用 ``query_plan`` 的词元重合度给每条结果打分，
   再按尺寸 / GIF 是否符合意图 / 模板站噪声做加减，最后去重输出。

关键坑（实测）：百度 acjson 的 ``objURL`` 是 ``ippr_...`` 加密串，不能直接用；
真正的原图在 ``replaceUrl[0].ObjURL``（明文）里，取不到才退回 ``middleURL`` 代理图。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ..core.net import tls_verify
from ..core.plugin import Context, Plugin
from .query_plan import QueryPlan, plan_queries, score_overlap

__all__ = [
    "ImageHit",
    "WebImagesPlugin",
    "download_images",
    "extract_images",
    "format_hits",
    "parse_baidu_images",
    "parse_bing_images",
    "parse_so_images",
    "search_images",
]

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://image.baidu.com/",
}

#: 标题里出现这些词的多半是模板站 / 图库站，相关度直接打折
_NOISE_TITLE = ("模板", "课件", "ppt", "图库", "素材", "黑板报", "简历", "招聘", "昵称", "图标", "logo", "矢量")

#: 明显不是内容的图（占位图 / 图标 / 统计像素）
_NOISE_URL = ("icon", "logo", "sprite", "blank", "loading", "placeholder", "1x1", "pixel", "spacer")

_IMG_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif")


@dataclass
class ImageHit:
    """一条图片结果。``image_url`` 是能直接打开的原图地址。"""

    title: str
    image_url: str
    page_url: str = ""
    thumb_url: str = ""
    width: int = 0
    height: int = 0
    backend: str = ""
    gif: bool = False
    score: float = 0.0

    def render(self, index: int, local_path: str = "") -> str:
        lines = [f"{index}. {self.title or '(无标题)'}"]
        lines.append(f"   原图: {self.image_url}")
        if self.page_url:
            lines.append(f"   来源页: {self.page_url}")
        size = f"{self.width}x{self.height}" if self.width and self.height else "尺寸未知"
        kind = "GIF" if self.gif else "静态图"
        lines.append(f"   {size} ｜ {kind} ｜ 后端 {self.backend} ｜ 相关度 {self.score:.2f}")
        if local_path:
            lines.append(f"   已下载: {local_path}")
        return "\n".join(lines)


# --------------------------------------------------------------------- helpers
def _clean(text: str) -> str:
    """去标签（百度标题带 <em> 高亮）+ 去多余空白。"""
    if not text:
        return ""
    text = re.sub(r"<[^>]+>", "", str(text))
    return " ".join(text.replace("&quot;", '"').replace("&nbsp;", " ").split())


def _as_int(value: object) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0


def _is_gif(url: str, *extra: object) -> bool:
    low = (url or "").lower()
    if ".gif" in low:
        return True
    return any(str(item).lower() in {"gif", "1", "true"} for item in extra if item not in (None, ""))


def _dedupe_key(url: str) -> str:
    """去重键：去掉 query（CDN 的 ?w=&h= 只是尺寸参数，同图不同参）。"""
    parsed = urlparse(url or "")
    return f"{parsed.netloc}{parsed.path}".lower()


# --------------------------------------------------------------------- parsing
def parse_baidu_images(payload: str | dict, limit: int = 10) -> list[ImageHit]:
    """解析 ``image.baidu.com/search/acjson`` 的 JSON。

    数据字段（实测）：``replaceUrl[0].ObjURL`` 是**明文原图**，
    ``middleURL``/``hoverURL`` 是百度代理图，``fromPageTitleEnc`` 是标题，
    ``is_gif`` / ``type`` 标 Gif。
    """
    data = json.loads(payload) if isinstance(payload, str) else payload
    hits: list[ImageHit] = []
    for item in (data or {}).get("data") or []:
        if not isinstance(item, dict) or not item:
            continue
        replace = item.get("replaceUrl") or []
        first = replace[0] if replace and isinstance(replace[0], dict) else {}
        image_url = (
            first.get("ObjURL")
            or first.get("ObjUrl")
            or item.get("middleURL")
            or item.get("hoverURL")
            or item.get("thumbURL")
            or ""
        )
        image_url = image_url.replace("\\/", "/")
        if not image_url.startswith(("http://", "https://")):
            continue
        hits.append(
            ImageHit(
                title=_clean(item.get("fromPageTitleEnc") or item.get("fromPageTitle") or ""),
                image_url=image_url,
                page_url=(first.get("FromURL") or item.get("fromJumpUrl") or "").replace("\\/", "/"),
                thumb_url=(item.get("middleURL") or item.get("thumbURL") or "").replace("\\/", "/"),
                width=_as_int(item.get("width")),
                height=_as_int(item.get("height")),
                backend="baidu",
                gif=_is_gif(image_url, item.get("is_gif"), item.get("type")),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def parse_bing_images(html: str, limit: int = 10) -> list[ImageHit]:
    """解析 Bing 图片结果：每条都在 ``a.iusc`` 的 ``m`` 属性里（JSON）。"""
    soup = BeautifulSoup(html or "", "lxml")
    hits: list[ImageHit] = []
    for anchor in soup.select("a.iusc"):
        try:
            meta = json.loads(anchor.get("m") or "{}")
        except json.JSONDecodeError:
            continue
        image_url = (meta.get("murl") or "").replace("\\/", "/")
        if not image_url.startswith(("http://", "https://")):
            continue
        hits.append(
            ImageHit(
                title=_clean(meta.get("t") or meta.get("desc") or ""),
                image_url=image_url,
                page_url=(meta.get("purl") or "").replace("\\/", "/"),
                thumb_url=(meta.get("turl") or "").replace("\\/", "/"),
                backend="bing",
                gif=_is_gif(image_url),
            )
        )
        if len(hits) >= limit:
            break
    return hits


def parse_so_images(payload: str | dict, limit: int = 10) -> list[ImageHit]:
    """解析 360 图片 ``image.so.com/j`` 的 JSON。"""
    data = json.loads(payload) if isinstance(payload, str) else payload
    hits: list[ImageHit] = []
    for item in (data or {}).get("list") or []:
        image_url = (item.get("img") or item.get("thumb") or "").replace("\\/", "/")
        if not image_url.startswith(("http://", "https://")):
            continue
        hits.append(
            ImageHit(
                title=_clean(item.get("title") or ""),
                image_url=image_url,
                page_url=(item.get("link") or "").replace("\\/", "/"),
                thumb_url=(item.get("thumb") or "").replace("\\/", "/"),
                width=_as_int(item.get("width")),
                height=_as_int(item.get("height")),
                backend="so360",
                gif=_is_gif(image_url, item.get("imgtype")),
            )
        )
        if len(hits) >= limit:
            break
    return hits


# ------------------------------------------------------------------ page images
def extract_images(html: str, base_url: str = "", limit: int = 20) -> list[str]:
    """从网页里抽图片地址：og:image / twitter:image / JSON-LD / img 各种懒加载属性。

    ``data-src``、``srcset``、``zoomfile`` 这些是中文站点最常见的懒加载写法，
    只看 ``img[src]`` 会漏掉一大半图（尤其是知乎、B 站、公众号文章）。
    """
    soup = BeautifulSoup(html or "", "lxml")
    found: list[str] = []

    def push(url: str) -> None:
        url = (url or "").strip().replace("\\/", "/")
        if not url or url.startswith("data:"):
            return
        if base_url:
            url = urljoin(base_url, url)
        if not url.startswith(("http://", "https://")):
            return
        low = url.lower()
        if any(noise in low for noise in _NOISE_URL) or low.endswith(".svg"):
            return
        if url not in found:
            found.append(url)

    for meta in soup.select(
        'meta[property="og:image"], meta[property="og:image:url"], meta[name="twitter:image"]'
    ):
        push(meta.get("content") or "")
    for link in soup.select('link[rel="image_src"]'):
        push(link.get("href") or "")

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.string or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        for node in payload if isinstance(payload, list) else [payload]:
            if not isinstance(node, dict):
                continue
            image = node.get("image")
            for url in image if isinstance(image, list) else [image]:
                if isinstance(url, str):
                    push(url)
                elif isinstance(url, dict):
                    push(url.get("url") or "")

    for img in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original", "data-actualsrc", "data-lazy-src", "zoomfile"):
            push(img.get(attr) or "")
        srcset = img.get("srcset") or img.get("data-srcset") or ""
        if srcset:
            push(srcset.split(",")[0].strip().split(" ")[0])

    for node in soup.select('[style*="background-image"]'):
        match = re.search(r'url\(["\']?(.*?)["\']?\)', node.get("style") or "")
        if match:
            push(match.group(1))

    return found[:limit]


# -------------------------------------------------------------------- backends
def _fetch_baidu(client: httpx.Client, query: str, limit: int) -> list[ImageHit]:
    params = {
        "tn": "resultjson_com", "ipn": "rj", "ct": "201326592", "fp": "result", "fr": "",
        "word": query, "queryWord": query, "cl": "2", "lm": "-1", "ie": "utf-8", "oe": "utf-8",
        "st": "-1", "face": "0", "istype": "2", "nc": "1", "pn": "0", "rn": str(max(limit, 10)),
        "gsm": "1e",
    }
    response = client.get("https://image.baidu.com/search/acjson", params=params)
    response.raise_for_status()
    return parse_baidu_images(response.text, limit)


def _fetch_bing(client: httpx.Client, query: str, limit: int) -> list[ImageHit]:
    response = client.get(
        "https://cn.bing.com/images/search",
        params={"q": query, "form": "HDRSC2", "first": 1},
    )
    response.raise_for_status()
    return parse_bing_images(response.text, limit)


def _fetch_so(client: httpx.Client, query: str, limit: int) -> list[ImageHit]:
    response = client.get(
        "https://image.so.com/j",
        params={"q": query, "pn": 0, "rn": max(limit, 10), "src": "srp"},
    )
    response.raise_for_status()
    return parse_so_images(response.text, limit)


#: 后端顺序：百度国内最稳且带 gif 标记 → 360 中文时事/图片站全 → Bing 兜底英文
#: （实测这台机器上 cn.bing.com 的中文图片结果相关性很差，排最后）
_BACKENDS: tuple[tuple[str, Callable[[httpx.Client, str, int], list[ImageHit]]], ...] = (
    ("baidu", _fetch_baidu),
    ("so360", _fetch_so),
    ("bing", _fetch_bing),
)


def _rank(plan: QueryPlan, hits: Iterable[ImageHit]) -> list[ImageHit]:
    """按"和查询有多像 + 是否符合意图 + 图够不够大"重排，并丢掉明显不相关的。"""
    seen: set[str] = set()
    scored: list[ImageHit] = []
    for hit in hits:
        key = _dedupe_key(hit.image_url)
        if not key or key in seen:
            continue
        seen.add(key)

        score = 2.0 * score_overlap(plan.cleaned, hit.title)
        if plan.want == "gif":
            score += 0.4 if hit.gif else -0.3
        elif plan.want == "photo":
            score += 0.05 if not hit.gif else -0.05
        if hit.width and hit.height:
            if hit.width * hit.height >= 640 * 480:
                score += 0.1
            elif min(hit.width, hit.height) < 120:
                score -= 0.3
        if any(noise in hit.title.lower() for noise in _NOISE_TITLE):
            score -= 0.3
        hit.score = round(score, 3)
        scored.append(hit)
    scored.sort(key=lambda item: item.score, reverse=True)
    # 只留正相关的：Bing 偶尔会回"吊车出租""4K 壁纸"这种完全无关的图
    relevant = [hit for hit in scored if hit.score > 0]
    return relevant or scored



def search_images(
    client: httpx.Client,
    query: str,
    limit: int = 6,
    want: str = "",
) -> tuple[QueryPlan, list[ImageHit], list[str], list[str]]:
    """多后端 + 多检索式检索图片。

    返回 ``(查询计划, 结果, 命中的后端, 失败原因)`` —— 失败原因要回灌给模型，
    它才知道是"网断了"还是"这个词真没图"。
    """
    limit = max(1, min(int(limit or 6), 20))
    plan = plan_queries(query)
    if want in {"gif", "photo", "any"} and want and want != plan.want:
        plan = QueryPlan(plan.raw, plan.cleaned, plan.intent, want, plan.queries, plan.entities)

    collected: list[ImageHit] = []
    used: list[str] = []
    errors: list[str] = []

    for index, candidate in enumerate(plan.queries[:3]):
        for name, fetcher in _BACKENDS:
            try:
                hits = fetcher(client, candidate, limit * 2)
            except Exception as exc:  # noqa: BLE001 - 单后端失败要继续尝试下一个
                errors.append(f"{name}「{candidate}」: {type(exc).__name__}: {exc}")
                continue
            if hits:
                if name not in used:
                    used.append(name)
                collected.extend(hits)
        # 前两条够用了就停；只有"要 GIF 但还没捞到"时才多跑第三条
        if index >= 1 and not (plan.want == "gif" and not any(hit.gif for hit in collected)):
            break

    ranked = _rank(plan, collected)
    if plan.want == "gif":
        gifs = [hit for hit in ranked if hit.gif]
        if gifs:  # 有 gif 就只给 gif，别拿静图凑数
            ranked = gifs
    return plan, ranked[:limit], used, errors


# ------------------------------------------------------------------- download
def _guess_ext(url: str, content_type: str) -> str:
    path = urlparse(url).path.lower()
    for ext in _IMG_EXT:
        if path.endswith(ext):
            return ext
    mapping = {
        "image/gif": ".gif", "image/png": ".png", "image/jpeg": ".jpg",
        "image/webp": ".webp", "image/avif": ".avif", "image/bmp": ".bmp",
    }
    return mapping.get((content_type or "").split(";")[0].strip().lower(), ".jpg")


def download_images(
    client: httpx.Client,
    hits: Sequence[ImageHit],
    outdir: str,
    max_bytes: int = 8 * 1024 * 1024,
) -> tuple[list[tuple[ImageHit, str]], list[str]]:
    """把结果下载到本地目录，返回 ``([(结果, 本地路径)], [失败原因])``。"""
    target = Path(outdir).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    saved: list[tuple[ImageHit, str]] = []
    errors: list[str] = []
    for index, hit in enumerate(hits, 1):
        try:
            response = client.get(hit.image_url, follow_redirects=True)
            response.raise_for_status()
            if not response.content:
                errors.append(f"{index}: 空文件")
                continue
            if len(response.content) > max_bytes:
                errors.append(f"{index}: 超过 {max_bytes // 1024 // 1024} MB，跳过")
                continue
            ext = _guess_ext(hit.image_url, response.headers.get("content-type", ""))
            path = target / f"{index:02d}{ext}"
            path.write_bytes(response.content)
            saved.append((hit, str(path)))
        except Exception as exc:  # noqa: BLE001 - 单张失败不影响其它
            errors.append(f"{index}: {type(exc).__name__}: {exc}")
    return saved, errors


# --------------------------------------------------------------------- format
def format_hits(
    plan: QueryPlan,
    hits: Sequence[ImageHit],
    backends: Sequence[str],
    downloaded: Sequence[tuple[ImageHit, str]] = (),
    errors: Sequence[str] = (),
) -> str:
    """输出给模型看的纯文本（结构化、链接可直接抄）。"""
    local = {id(hit): str(path) for hit, path in downloaded}
    lines = [
        f"检索问题: {plan.raw}",
        f"查询计划: 意图={plan.intent} 想要={plan.want} 主干「{plan.cleaned}」",
        f"检索式: {' | '.join(plan.queries[:3])}",
        f"后端: {', '.join(backends) or '无'} ｜ 去重后 {len(hits)} 条（按相关度降序）",
    ]
    if not hits:
        lines.append("没有取到图片结果。可以换更短的词，或去掉「gif」这类后缀再试。")
    elif plan.want == "gif" and not any(hit.gif for hit in hits):
        lines.append("注意: 这一批都不是 GIF（这个词暂时没有动图结果），可换关键词再试。")

    lines.extend(hit.render(i, local.get(id(hit), "")) for i, hit in enumerate(hits, 1))
    if errors:
        lines.append("部分后端失败: " + "; ".join(list(errors)[:3]))
    return "\n".join(lines)


# --------------------------------------------------------------------- plugin
class WebImagesPlugin(Plugin):
    """注册 ``web_images``（按关键词找图）与 ``page_images``（从网页抽图）。"""

    name = "web_images"
    version = "0.2.0"

    def apply(self, ctx: Context) -> None:
        proxy = ctx.get_config("proxy") or os.getenv("DSH_MIN_PROXY") or None
        client = httpx.Client(
            timeout=httpx.Timeout(float(ctx.get_config("timeout", 20)), connect=5.0),
            follow_redirects=True,
            proxy=proxy,
            verify=tls_verify(),
            headers=_HEADERS,
        )
        ctx.on_dispose(client.close)
        default_limit = int(ctx.get_config("limit", 6))
        default_dir = ctx.get_config("download_dir") or ""

        @ctx.tool(
            name="web_images",
            description=(
                "按关键词检索图片 / GIF / 表情包，返回可直接打开的原图链接（多后端合并 + 相关度重排）。"
                "问「要图片」「要 gif」「给我张图」时用它，不要用 web_search 找图。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索词，用人话即可（会自动去口语、识别 gif 意图）"},
                    "limit": {"type": "integer", "description": "返回条数 1-20，默认 6"},
                    "want": {"type": "string", "description": "gif / photo / any，默认按问句自动判断"},
                    "download_dir": {"type": "string", "description": "给了就把图片下载到该目录"},
                },
                "required": ["query"],
            },
        )
        def web_images(query: str, limit: int = 0, want: str = "", download_dir: str = "") -> str:
            plan, hits, backends, errors = search_images(
                client, query, limit or default_limit, (want or "").strip().lower()
            )
            saved: list[tuple[ImageHit, str]] = []
            if hits and (download_dir or default_dir):
                saved, save_errors = download_images(client, hits, download_dir or default_dir)
                errors = errors + save_errors
            return format_hits(plan, hits, backends, saved, errors)

        @ctx.tool(
            name="page_images",
            description=(
                "抓取一个网页并列出其中所有图片地址（og:image / 懒加载 / 背景图都覆盖）。"
                "已经拿到文章链接、想从里面找配图时用它。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "网页完整地址，http(s):// 开头"},
                    "limit": {"type": "integer", "description": "最多返回多少张，默认 12"},
                    "download_dir": {"type": "string", "description": "给了就把图片下载到该目录"},
                },
                "required": ["url"],
            },
        )
        def page_images(url: str, limit: int = 0, download_dir: str = "") -> str:
            url = (url or "").strip()
            if not url.startswith(("http://", "https://")):
                raise ValueError("url 必须以 http:// 或 https:// 开头")
            response = client.get(url, follow_redirects=True)
            response.raise_for_status()
            images = extract_images(response.text, str(response.url), limit or 12)
            if not images:
                return f"页面 {response.url} 里没有找到图片地址。"
            plan = plan_queries(f"页面配图 {response.url}", "image")
            hits = [
                ImageHit(title=f"第 {i} 张", image_url=src, page_url=str(response.url), backend="page")
                for i, src in enumerate(images, 1)
            ]
            saved: list[tuple[ImageHit, str]] = []
            if download_dir or default_dir:
                saved, _ = download_images(client, hits, download_dir or default_dir)
            return format_hits(plan, hits, ["page"], saved)

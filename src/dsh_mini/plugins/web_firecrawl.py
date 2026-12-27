"""web_firecrawl 插件：可选的 Firecrawl 云端抓取增强。

Firecrawl（https://firecrawl.dev）是第三方云端「网页转 Markdown」服务：在它自己的
云端用无头浏览器 + 代理池渲染目标页，把干净的 Markdown / 正文返回给你。它对一批
本机直连拿不到的英文 / 专业一手信源（Forbes 深度报道、英文维基、Discogs、机构公告
等）的反爬比本地 httpx + 无头浏览器更稳，正好补 web_fetch 的英文信源召回短板。

为什么做成「可选增强」而不是替换 web_fetch：

- Firecrawl 云 API（``api.firecrawl.dev``）在大陆没有直连端点，且评测平台（
  harness-bench）的 Runner 只放行到平台模型网关的受限代理流量，几乎到不了
  firecrawl 云。硬接进去，评测时必然超时 / 403。
- 所以本插件只在**同时满足**「配了 ``FIRECRAWL_API_KEY`` 且能连上云 API」时才注册
  工具；否则静默跳过（不注册、不报错），评测主链路完全不受影响。
- 即便注册了，云 API 连不上时也返回「改走 web_fetch」的明确提示，绝不卡死模型。

工具形态：暴露一个 ``web_firecrawl``（scrape 单页），另把 ``/v2/search`` 注入到
web_search 的 fan-out 作为一路独立索引角度 —— 中文免 key 降级链有系统性索引盲区
（抖音分享页、淘宝百科、知乎问答、英文一手站），云端索引能补上这部分召回。
不做 map / crawl（异步任务轮询 + 额外额度消耗，超出最小目标）。
"""

from __future__ import annotations

import json
import os
from urllib.parse import urlparse

import httpx

from ..core.net import tls_verify
from ..core.plugin import Context, Plugin

__all__ = ["WebFirecrawlPlugin", "is_quota_error", "scrape_page", "search_web"]

#: Firecrawl 云端默认 base URL。可用 ``FIRECRAWL_BASE_URL`` 覆盖（自托管实例时）。
_DEFAULT_BASE_URL = "https://api.firecrawl.dev"


def _firecrawl_client(base_url: str, api_key: str, timeout: float, proxy: str | None):
    """建一个直连 Firecrawl 云 API 的 httpx 客户端。

    ``trust_env=True``（默认）让它自动继承 ``HTTPS_PROXY`` 等环境代理，与 LLM 客户端
    一致；显式传 ``proxy``（来自预设或 DSH_MIN_PROXY）时优先用显式代理。
    """
    # 自托管实例在 127.0.0.1；不能继承 Runner 为平台模型注入的 HTTPS_PROXY，
    # 否则本机抓取请求会被送去模型代理而失败。
    loopback = urlparse(base_url).hostname in ("127.0.0.1", "localhost", "::1")
    return httpx.Client(
        base_url=base_url,
        timeout=timeout,
        follow_redirects=True,
        proxy=proxy,
        trust_env=not loopback,
        verify=tls_verify(),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )


def scrape_page(
    client: httpx.Client,
    url: str,
    max_chars: int = 6000,
    formats: str = "markdown",
) -> str:
    """调 Firecrawl 云 API 抓取单页，返回给模型的文本。失败抛 ``httpx.HTTPError``。

    返回格式与 web_fetch 的 ``fetch_page`` 对齐：``URL: ...`` 开头，正文随后，
    过长时按 ``max_chars`` 截断。这样模型无需感知底层是本地抓取还是云端抓取。
    """
    payload: dict[str, object] = {"url": url, "formats": [formats]}
    # 云端 2026 起废弃了 /v1/scrape（返回 410 ENDPOINT_REMOVED），统一走 /v2/scrape。
    response = client.post("/v2/scrape", json=payload)
    response.raise_for_status()
    data = response.json()
    success = data.get("success")
    if not success:
        # 云端明确返回 success=false：把错误信息透出，交给调用方降级。
        error = data.get("error") or "unknown error"
        raise httpx.HTTPStatusError(
            f"Firecrawl 抓取失败：{error}",
            request=response.request,
            response=response,
        )
    body = data.get("data") or {}
    # 云端返回的是 dict，markdown 字段在 data.markdown；自托管老版本可能返回 str。
    if isinstance(body, dict):
        text = body.get("markdown") or body.get("html") or body.get("text") or ""
    else:
        text = str(body)
    text = (text or "").strip()
    if not text:
        raise httpx.HTTPStatusError(
            "Firecrawl 返回空正文（页面可能为空或需要登录）",
            request=response.request,
            response=response,
        )
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n…（原文共 {len(text)} 字符，已截断）"
    return f"URL: {url}\n\n[Firecrawl 云端抓取]\n{text}"


def search_web(client: httpx.Client, query: str, limit: int = 5) -> list[tuple[str, str, str]]:
    """调 Firecrawl ``/v2/search``，返回 [(title, url, snippet), ...]。

    云端走的是独立于中文免 key 降级链的另一套索引，能召回抖音分享页、淘宝
    百科、知乎问答和英文一手站。失败抛异常，由 ``web_search`` 侧静默跳过。
    """
    payload: dict[str, object] = {"query": query, "limit": max(1, min(int(limit or 5), 10))}
    response = client.post("/v2/search", json=payload)
    response.raise_for_status()
    data = response.json()
    body = data.get("data")
    rows = body if isinstance(body, list) else (
        (body.get("web") or []) if isinstance(body, dict) else []
    )
    out: list[tuple[str, str, str]] = []
    for h in rows:
        if not isinstance(h, dict):
            continue
        url = str(h.get("url") or "")
        if url.startswith(("http://", "https://")):
            out.append((
                str(h.get("title") or ""),
                url,
                str(h.get("description") or h.get("snippet") or ""),
            ))
    return out[:10]


#: 云端额度耗尽 / key 失效的 HTTP 状态：402 insufficient_credits、401 未授权、
#: 403 被拒。这类错误不是偶发失败，继续调用只会让每个检索角度 / 每次抓页都
#: 多等一次往返，所以命中一次就在本次会话内熔断，不再发请求。
_QUOTA_STATUS = frozenset({401, 402, 403})


def is_quota_error(exc: BaseException) -> bool:
    """这个异常是不是「额度用完 / key 失效」这类继续重试也没用的硬错误？"""
    response = getattr(exc, "response", None)
    if getattr(response, "status_code", 0) in _QUOTA_STATUS:
        return True
    return "insufficient_credits" in str(exc).lower()


def _disabled_hint() -> str:
    """没配 key 时给模型的话：直接引导它用已有的 web_fetch，不做任何额外动作。"""
    return (
        "Firecrawl 云端抓取未启用（未配置 FIRECRAWL_API_KEY）。"
        "请改用 web_fetch 抓取该页面，或用 web_search 搜摘要 / 转载页。"
    )


class WebFirecrawlPlugin(Plugin):
    """注册 ``web_firecrawl`` 工具（可选：有 key 才注册）。"""

    name = "web_firecrawl"
    version = "0.1.0"

    def apply(self, ctx: Context) -> None:
        api_key = ctx.get_config("api_key") or os.getenv("FIRECRAWL_API_KEY")
        # 没配 key：不注册工具，静默跳过——评测主链路不受影响。
        if not api_key or not str(api_key).strip():
            return

        api_key = str(api_key).strip()
        base_url = (
            ctx.get_config("base_url")
            or os.getenv("FIRECRAWL_BASE_URL")
            or _DEFAULT_BASE_URL
        ).rstrip("/")
        timeout = float(ctx.get_config("timeout", 25))
        proxy = ctx.get_config("proxy") or os.getenv("DSH_MIN_PROXY") or None
        default_chars = int(ctx.get_config("max_chars", 6000))

        # 刻意不调用 inherit_tls_env()：headless.main() 在装配任何客户端前已统一处理
        # 平台临时 CA。这里再调一次会在「本地自测」环境把 WorkBuddy 注入的自签名
        # NODE_EXTRA_CA_CERTS 归一成 SSL_CERT_FILE，导致访问 firecrawl 公网 API
        # 时 CERTIFICATE_VERIFY_FAILED（云端抓取整条链路静默失效）。
        # firecrawl 走公网，用 httpx 默认 CA 链最稳；平台已设的 SSL_CERT_FILE
        # 由 headless 统一继承，本插件尊重但不主动改写。

        injected = ctx.get_config("client")  # 测试注入点：给 MockTransport client 不联网
        client = injected or _firecrawl_client(base_url, api_key, timeout, proxy)
        if injected is None:
            ctx.on_dispose(client.close)

        # ★ 让 firecrawl 真正「用得多」：注入到 web_fetch 的降级链。
        # 本地抓取 403 / 验证码 / 空壳 / 连接重置时，web_fetch 会自动调这里，
        # 用云端代理池把原文抓回来 —— 不依赖模型主动想起这个工具。
        from .web_fetch import set_firecrawl_scrape

        # 额度耗尽 / key 失效的熔断标记：一旦命中就不再往云端发请求，免得每个
        # 检索角度、每次抓页都多等一次必然失败的往返。
        quota = {"reason": ""}

        def _mark_quota(exc: BaseException) -> None:
            if not quota["reason"] and is_quota_error(exc):
                response = getattr(exc, "response", None)
                code = getattr(response, "status_code", "?")
                quota["reason"] = f"HTTP {code}"

        def _cloud_scrape(url: str, max_chars: int, via: str) -> str:
            if quota["reason"]:
                return ""
            try:
                return scrape_page(client, url, max_chars)
            except Exception as exc:  # noqa: BLE001 - 云端失败返回空串，web_fetch 继续走搜索降级
                _mark_quota(exc)
                return ""

        set_firecrawl_scrape(_cloud_scrape)
        ctx.on_dispose(lambda: set_firecrawl_scrape(None))

        # ★ 补召回盲区：把 /v2/search 注入 web_search 的 fan-out，作为一路独立索引。
        # 中文降级链对「抖音 / 淘宝 / 知乎 / 英文一手站」这类孤岛内容有系统性盲区
        # （实测同一条查询本地返回的全是无关首页，云端直接命中答案页）。
        # 自托管还需要另配 SearXNG，/v2/search 才有结果；当前本机实例未配，
        # 返回 0 条。若把它登记成“可用云端搜索”，还会让 web_search 误以为有
        # 付费/云端索引而放弃 site: 查询改写。所以自托管默认只启用 scrape
        # 兜底，不注册 search；将来配好 SearXNG 可用 FIRECRAWL_LOCAL_SEARCH=1 打开。
        loopback = urlparse(base_url).hostname in ("127.0.0.1", "localhost", "::1")
        local_search = os.getenv("FIRECRAWL_LOCAL_SEARCH", "").strip().lower() in ("1", "true", "yes", "on")
        if not loopback or local_search:
            from .web_search import set_firecrawl_search

            def _cloud_search(q: str, lim: int) -> list[tuple[str, str, str]]:
                if quota["reason"]:
                    return []
                try:
                    return search_web(client, q, lim)
                except Exception as exc:  # noqa: BLE001 - 云端失败/限流，本地角度照常返回
                    _mark_quota(exc)
                    return []

            set_firecrawl_search(_cloud_search)
            ctx.on_dispose(lambda: set_firecrawl_search(None))

        @ctx.tool(
            name="web_firecrawl",
            description=(
                "用 Firecrawl 云端抓取网页正文（返回干净的 Markdown）。"
                "适合本机直连拿不到、被反爬挡住的英文 / 专业一手信源"
                "（如 Forbes 深度报道、英文维基、Discogs、机构公告）。"
                "未配置时不可用；云端抓取失败会自动提示改走 web_fetch，不要反复重试同一个地址。"
                "max_chars 控制返回正文长度，默认 6000。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的完整网址，http(s):// 开头"},
                    "max_chars": {"type": "integer", "description": "正文最大字符数，默认 6000"},
                },
                "required": ["url"],
            },
        )
        def web_firecrawl(url: str, max_chars: int = 0) -> str:
            url = (url or "").strip()
            if not url.startswith(("http://", "https://")):
                raise ValueError("url 必须以 http:// 或 https:// 开头")
            if quota["reason"]:
                return (
                    f"Firecrawl 云端已熔断（{quota['reason']}：额度耗尽或 key 失效），本次会话不再调用。\n"
                    "请改用 web_fetch 抓取该页面，或用 web_search 搜摘要 / 转载页。"
                )
            try:
                return scrape_page(client, url, max_chars or default_chars)
            except httpx.HTTPStatusError as exc:
                # 云端明确拒绝 / 页面异常：给降级提示，别让模型原地重试烧预算。
                code = exc.response.status_code if exc.response is not None else "?"
                detail = str(exc).splitlines()[0][:200] if str(exc) else "HTTP error"
                return (
                    f"Firecrawl 云端抓取失败（HTTP {code}）：{detail}\n"
                    "改用 web_fetch 抓这个页面，或用 web_search 搜它的摘要 / 转载页；"
                    "不要再用 web_firecrawl 重试同一个地址。"
                )
            except httpx.HTTPError as exc:
                # 连不上云 API（网络 / 超时 / TLS）——大概率是环境出不了外网到 firecrawl。
                return (
                    f"Firecrawl 云端抓取失败（网络错误：{type(exc).__name__}）。\n"
                    "当前环境可能访问不到 Firecrawl 云，请改用 web_fetch 或 web_search。"
                )

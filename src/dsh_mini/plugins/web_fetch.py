"""web_fetch 插件：抓取网页并抽取正文。

对照 dsh 的 attachment/web 能力，这里只保留最小可用版本：
- httpx 抓取（跟随跳转、自动识别编码、超时可控）；
- BeautifulSoup 去掉 script/style/nav/footer 等噪声，只留正文文本；
- 按 ``max_chars`` 截断，避免把上下文塞爆；
- client 通过 ``ctx.on_dispose`` 关闭，插件卸载不留连接。
"""

from __future__ import annotations

import io
import os

import httpx
from bs4 import BeautifulSoup

from ..core.plugin import Context, Plugin
from ..core.text import looks_like_block_page
from .web_images import extract_images

__all__ = ["WebFetchPlugin", "extract_text", "fetch_page", "looks_like_pdf", "pdf_to_text"]


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_NOISE = ("script", "style", "noscript", "nav", "footer", "header", "aside", "form", "iframe", "svg")

#: 站点明确拒绝抓取时给模型的话。真实查询里 403 基本集中在知乎 / 小红书 / 百度百科 /
#: UNESCO 这类反爬站，模型看到一句「HTTPStatusError: 403」只会换个 URL 再撞一次，
#: 白白烧掉一步；告诉他改搜摘要，往往一次就能拿到数字。
_BLOCKED_HINT = (
    "抓取失败：{url} 返回 {code}（站点拒绝抓取，通常要登录或有反爬）。\n"
    "不要再用这个地址重试，也不要猜它的其他路径。改走这两条：\n"
    "1) 用 web_search 搜「{topic}」，答案（数字 / 年份 / 人名）经常直接写在搜索结果摘要里；\n"
    "2) 搜同一条消息的转载页（搜狐 / 网易 / 新浪 / 百家号 / 澎湃）再抓那个页面。"
)


def _status_hint(url: str, exc: "httpx.HTTPStatusError") -> str:
    """把 4xx/5xx 翻译成「下一步该干什么」，而不是把异常原样抛给模型。"""
    code = exc.response.status_code
    if code == 404:
        return (
            f"抓取失败：{url} 返回 404（页面不存在，可能已删除或改名）。"
            "换搜索结果里的另一条，或者用 web_search 重新搜更具体的关键词。"
        )
    if code not in (401, 403, 429):
        return (
            f"抓取失败：{url} 返回 {code}（站点临时故障或网关错误）。"
            "换搜索结果里的另一条试试，别在同一个地址上反复重试。"
        )
    topic = url.split("//")[-1].split("?")[0][:80]
    return _BLOCKED_HINT.format(url=url, code=code, topic=topic)


def _captcha_hint(url: str, final_url: str) -> str:
    """抓到的是验证码页（常见于百家号 / 知乎：跳转到 wappass、seccaptcha）。

    这种页 HTTP 是 200，正文却只有一个「百度安全验证」，直接回灌给模型等于喂噪声，
    而且它会以为「页面没内容」再抓一遍同一个站。
    """
    topic = url.split("//")[-1].split("?")[0][:80]
    return (
        f"抓取失败：{url} 被跳到了验证码页（{final_url}），正文拿不到。\n"
        "这个站在拦机器人，别再抓它的其他页面。改走这两条：\n"
        f"1) 用 web_search 搜「{topic}」，关键数字 / 年份常常直接写在摘要里；\n"
        "2) 搜同一条内容的转载页（搜狐 / 网易 / 新浪 / 澎湃 / 头条）再抓那个页面。"
    )



_PDF_MAX_PAGES = 8

#: 抓不动 PDF 时给模型的替代路径。港交所 / 巨潮的业绩公告都是 PDF，
#: 而「上市开支」这类数字只写在公告附注里，网页转述往往没有。
_PDF_FAILED_HINT = (
    "抓取失败：{url} 是 PDF，但正文没能解析出来（可能是扫描件或加密文件）。\n"
    "改走这两条：1) 用 web_search 搜「{topic}」+ 关键词（如「上市开支」「附注」），"
    "财经媒体 / 雪球 / 微信的转述里经常直接带数字；"
    "2) 换该公司的网页版业绩稿（投资者关系页 / 富途 / 新浪财经公告频道）。"
)


def looks_like_pdf(content_type: str, url: str, head: bytes) -> bool:
    """判断响应是不是 PDF：看 content-type、路径后缀，再看文件头 ``%PDF-``。"""
    if "pdf" in (content_type or "").lower():
        return True
    if (url or "").lower().split("?")[0].endswith(".pdf"):
        return True
    return (head or b"")[:5] == b"%PDF-"


def pdf_to_text(data: bytes, max_chars: int = 6000, max_pages: int = _PDF_MAX_PAGES) -> str:
    """抽 PDF 正文（只读前 ``max_pages`` 页，够公告的关键附注用）。

    依赖 pypdf，缺依赖或解析失败都返回空串，让调用方给「改搜摘要」的提示，
    而不是把异常抛给模型。扫描件（没有文字层）同样会返回空串。
    """
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - 环境里没装 pypdf
        return ""
    try:
        reader = PdfReader(io.BytesIO(data))
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001 - 解不开就按扫描件处理
                return ""
        chunks = []
        for page in list(reader.pages)[:max_pages]:
            chunks.append(page.extract_text() or "")
    except Exception:  # noqa: BLE001 - 损坏的 PDF 不该让工具崩
        return ""
    lines = [" ".join(line.split()) for line in "\n".join(chunks).splitlines()]
    text = "\n".join(line for line in lines if line)
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n…（PDF 已截断，抽取长度 {len(text)} 字符）"
    return text


def extract_text(html: str, max_chars: int = 6000) -> str:
    """从 HTML 里抽正文文本（去掉脚本 / 导航等噪声）。"""
    soup = BeautifulSoup(html or "", "lxml")
    for tag in soup(_NOISE):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    body = soup.body or soup
    text = "\n".join(
        line.strip() for line in body.get_text("\n").splitlines() if line.strip()
    )
    if title:
        text = f"{title}\n\n{text}"
    if len(text) > max_chars:
        text = text[:max_chars] + f"\n…（已截断，原始长度 {len(text)} 字符）"
    return text


def fetch_page(
    client: httpx.Client,
    url: str,
    max_chars: int = 6000,
    include_images: bool = False,
) -> str:
    """抓取一个 URL 并返回 ``标题 + 正文`` 文本（可选附图片候选）。"""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头")
    try:
        response = client.get(url, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # 403/404 在真实查询里很常见（知乎、百度百科、UNESCO…）。抛异常只会让模型
        # 看到一行英文错误名，它往往就换个 URL 再撞一次；这里直接给「下一步怎么办」。
        return _status_hint(url, exc)
    content_type = response.headers.get("content-type", "")
    # 港交所 / 巨潮的公告、券商研报都是 PDF：正文只能靠解析，不能按 HTML 处理。
    if looks_like_pdf(content_type, str(response.url), response.content[:8]):
        body = pdf_to_text(response.content, max_chars)
        if not body:
            topic = url.split("//")[-1].split("?")[0][:80]
            return _PDF_FAILED_HINT.format(url=url, topic=topic)
        return f"URL: {response.url}\n\n[PDF 正文]\n{body}"
    if "html" not in content_type and "text" not in content_type and content_type:
        raise ValueError(f"不支持的内容类型: {content_type}（只抓 html / text / pdf）")
    if looks_like_block_page(response.text):
        return _captcha_hint(url, str(response.url))
    body = extract_text(response.text, max_chars)
    text = f"URL: {response.url}\n\n{body}"
    if include_images:
        images = extract_images(response.text, str(response.url), 12)
        if images:
            text += "\n\n页面图片候选:\n" + "\n".join(f"- {src}" for src in images)
    return text



class WebFetchPlugin(Plugin):
    """注册 ``web_fetch`` 工具。"""

    name = "web_fetch"
    version = "0.1.0"

    def apply(self, ctx: Context) -> None:
        proxy = ctx.get_config("proxy") or os.getenv("DSH_MIN_PROXY") or None
        client = httpx.Client(
            timeout=float(ctx.get_config("timeout", 25)),
            follow_redirects=True,
            proxy=proxy,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        ctx.on_dispose(client.close)
        default_chars = int(ctx.get_config("max_chars", 6000))

        @ctx.tool(
            name="web_fetch",
            description=(
                "抓取指定网页并返回正文纯文本（已去除脚本 / 导航），用于精读搜索结果。"
                "PDF（港交所 / 巨潮公告、研报）会直接抽文字层。"
                "需要页面里的配图时把 include_images 设成 true。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的完整网址，http(s):// 开头"},
                    "max_chars": {"type": "integer", "description": "正文最大字符数，默认 6000"},
                    "include_images": {"type": "boolean", "description": "是否附上页面图片地址，默认 false"},
                },
                "required": ["url"],
            },
        )
        def web_fetch(url: str, max_chars: int = 0, include_images: bool = False) -> str:
            return fetch_page(client, url, max_chars or default_chars, include_images)


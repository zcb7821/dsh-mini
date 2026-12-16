"""web_fetch 插件：抓取网页并抽取正文。

对照 dsh 的 attachment/web 能力，这里只保留最小可用版本：
- httpx 抓取（跟随跳转、自动识别编码、超时可控）；
- BeautifulSoup 去掉 script/style/nav/footer 等噪声，只留正文文本；
- 按 ``max_chars`` 截断，避免把上下文塞爆；
- client 通过 ``ctx.on_dispose`` 关闭，插件卸载不留连接。
"""

from __future__ import annotations

import io
import json
import os
import re

import httpx
from bs4 import BeautifulSoup

from ..core.net import tls_verify
from ..core.plugin import Context, Plugin
from ..core.text import looks_like_block_page, score_overlap
from .web_images import extract_images

__all__ = [
    "WebFetchPlugin",
    "extract_text",
    "fetch_page",
    "looks_like_pdf",
    "pdf_to_text",
    "recover_dynamic_text",
    "select_excerpt",
    "_pdf_image_fallback",
    "_render_fallback",
]


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

#: 反爬对抗：一个 UA 被 403 时依次换这些。搜索引擎蜘蛛 UA 对不少站点能绕过
#: 登录墙（站点为 SEO 放行），移动端 UA 对另一批站点有效。都是泛化手段，
#: 不针对具体站。
MOBILE_UA_FALLBACK = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

_FALLBACK_UAS = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 (compatible; Baiduspider/2.0; +http://www.baidu.com/search/spider.html)",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
)

_NOISE = ("script", "style", "noscript", "nav", "footer", "header", "aside", "form", "iframe", "svg")

#: 站点明确拒绝抓取时给模型的话。403 常见于社区 / 百科 / 机构站；模型看到一句
#: 「HTTPStatusError: 403」只会换个 URL 再撞一次，白白烧掉一步；告诉他改搜摘要，
#: 往往一次就能拿到数字。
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



_PDF_MAX_PAGES = 24


def _text_blocks(text: str, max_block: int = 450) -> list[str]:
    """把长正文按行 / 句聚成约 ``max_block`` 字的块，供相关性节选打分。"""
    blocks: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # 单行特别长（HTML 抽出来的整段）再按句号拆一次
        pieces = [line] if len(line) <= max_block else [
            p for p in re.split(r"(?<=[。！？!?；;])", line) if p.strip()
        ]
        for piece in pieces:
            if size + len(piece) > max_block and current:
                blocks.append("\n".join(current))
                current, size = [], 0
            current.append(piece)
            size += len(piece)
    if current:
        blocks.append("\n".join(current))
    return blocks


def select_excerpt(text: str, focus: str = "", max_chars: int = 6000) -> str:
    """长正文按 ``focus``（这页想查什么）节选相关段落，而不是从开头硬截断。

    机构公告 / 财报 PDF 的答案常在附注或表格里、长网页的答案常在中后段，
    只截前 6000 字等于把它们全丢掉。这里把正文分块，按与 ``focus`` 的字符
    覆盖度打分，取最相关的若干块按原文顺序拼起来；没给 focus 或没有相关块时
    退回原来的「从头截断」。
    """
    if len(text) <= max_chars:
        return text
    focus = (focus or "").strip()
    marker = f"\n…（原文共 {len(text)} 字符，已按检索要点节选最相关段落）"
    if not focus:
        limit = max(0, max_chars - len(marker))
        return text[:limit] + marker
    blocks = _text_blocks(text)
    if len(blocks) <= 1:
        limit = max(0, max_chars - len(marker))
        return text[:limit] + marker
    scored: list[tuple[float, int]] = []
    for index, block in enumerate(blocks):
        score = score_overlap(focus, block)
        if score >= 0.12:
            scored.append((score, index))
    if not scored:
        limit = max(0, max_chars - len(marker))
        return text[:limit] + marker
    scored.sort(key=lambda item: item[0], reverse=True)
    budget = max(0, max_chars - len(marker))
    chosen: dict[int, str] = {}
    used = 0
    # 开头块（标题 / 文档抬头）若很短也带上，上下文更完整
    if len(blocks[0]) <= 200:
        chosen[0] = blocks[0]
        used += len(blocks[0])
    for _, index in scored:
        block = blocks[index]
        if index in chosen:
            continue
        if used + len(block) > budget and chosen:
            continue
        chosen[index] = block
        used += len(block)
        if used >= budget:
            break
    if not chosen:
        limit = max(0, max_chars - len(marker))
        return text[:limit] + marker
    body = "\n…\n".join(chosen[index] for index in sorted(chosen))
    return body[:budget] + marker


def recover_dynamic_text(html: str, limit: int = 3000) -> str:
    """从「脚本渲染的空壳页」的内嵌数据里还原可见文字。

    SPA / 评论区 / 商品页把正文放在内联 JSON（``__NEXT_DATA__``、
    ``window.__INITIAL_STATE__`` 之类）里，服务器返回的 HTML 几乎没有正文。
    这里把 script / meta 里像人话的字符串（含中文或长英文句子）解码拼起来，
    只做通用提取，不依赖任何具体站点结构。
    """
    soup = BeautifulSoup(html or "", "lxml")
    chunks: list[str] = []
    seen: set[str] = set()

    def add(piece: str) -> bool:
        piece = " ".join(piece.split())
        if len(piece) < 8 or len(piece) > 300:
            return False
        if any(ch in piece for ch in "<>{}"):
            return False
        if not (re.search(r"[\u4e00-\u9fff]", piece) or re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{3,}", piece)):
            return False
        if re.search(r"function\s*\(|var\s+\w+\s*=|=>|\bpx\b|\bundefined\b", piece):
            return False
        if piece.lower() in seen:
            return False
        seen.add(piece.lower())
        chunks.append(piece)
        return sum(len(c) for c in chunks) >= limit

    for meta in soup.find_all("meta"):
        name = (meta.get("name") or meta.get("property") or "").lower()
        if name in ("description", "og:description") and meta.get("content"):
            if add(str(meta["content"])):
                break

    string_re = re.compile(r'"((?:[^"\\]|\\.){8,400})"')
    for script in soup.find_all("script"):
        raw = script.string or script.get_text() or ""
        if len(raw) < 20:
            continue
        for match in string_re.finditer(raw):
            value = match.group(1)
            if "\\u" in value or "\\n" in value:
                try:
                    value = json.loads(f'"{value}"')
                except Exception:  # noqa: BLE001 - 非法转义就按原文试
                    value = re.sub(
                        r"\\u([0-9a-fA-F]{4})",
                        lambda m: chr(int(m.group(1), 16)),
                        value,
                    )
            if add(value):
                break
        if sum(len(c) for c in chunks) >= limit:
            break
    return "\n".join(chunks)[:limit]


def _looks_mojibake(text: str) -> bool:
    """判断一段文本是不是「中文乱码」（CID 子集字体未映射导致的假文字）。

    港交所 / 巨潮的公告常用内嵌子集字体，pypdf 抽出来是 `ɪ̹ක˕` 这类
    稀见符号而非正常汉字。判据：中文类字符占比极低，却有大量私用区 / 组合
    变音 / 生僻符号。纯数字 + ASCII 的表不算乱码（那些照常可用）。
    """
    if not text:
        return False
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    letters = sum(1 for ch in text if ch.isalpha())
    if cjk > 0:
        # 有正常汉字就不是乱码
        return False
    if letters == 0:
        # 没有字母（纯数字/符号/空白）→ 不是乱码，只是没文字
        return False
    # 有字母却几乎没有汉字：若是中文 PDF，多半是 CID 乱码
    return True


def _extract_pdf_fitz(data: bytes, max_pages: int) -> str:
    """用 pymupdf(fitz) 抽 PDF 文字层，对 CID 子集字体中文更友好。失败返回空串。"""
    try:
        import pymupdf  # noqa: F401 - 延迟导入，避免强依赖

        doc = pymupdf.open(stream=data, filetype="pdf")
        chunks = []
        for page in list(doc)[:max_pages]:
            chunks.append(page.get_text() or "")
        doc.close()
    except Exception:  # noqa: BLE001 - fitz 不可用就退回 pypdf
        return ""
    return "\n".join(chunks)


def pdf_to_text(
    data: bytes, max_chars: int = 6000, max_pages: int = _PDF_MAX_PAGES, focus: str = ""
) -> str:
    """抽 PDF 正文并返回给模型的文本。

    优先用 pymupdf(fitz) 抽文字层——它对港交所/巨潮公告常用的内嵌子集字体
    （CID）中文提取更准，pypdf 抽这类 PDF 会乱码。fitz 不可用或抽出来是乱码
    时退回 pypdf；两者都拿不到就返回空串，交给调用方走「扫描件读图」兜底。

    关键数字常在附注 / 表格分页里，所以多读几页（上限 ``max_pages``），
    超过 ``max_chars`` 时按 ``focus``（这页想查什么）节选最相关的段落。
    """
    text = _extract_pdf_fitz(data, max_pages)
    if not text or _looks_mojibake(text):
        # fitz 没抽到或仍是乱码：退回 pypdf 再试一次
        text = _extract_pdf_pypdf(data, max_pages)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)
    if not text:
        return ""
    return select_excerpt(text, focus, max_chars)


def _extract_pdf_pypdf(data: bytes, max_pages: int) -> str:
    """用 pypdf 抽 PDF 文字层（fitz 的后备）。失败返回空串。"""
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
    return "\n".join(chunks)


def extract_text(html: str, max_chars: int = 6000, focus: str = "") -> str:
    """从 HTML 里抽正文文本（去掉脚本 / 导航等噪声）；过长时按 ``focus`` 节选。"""
    soup = BeautifulSoup(html or "", "lxml")
    description = ""
    meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if meta and meta.get("content"):
        description = " ".join(str(meta["content"]).split())
    for tag in soup(_NOISE):
        tag.decompose()
    title = soup.title.get_text(strip=True) if soup.title else ""
    body = soup.body or soup
    text = "\n".join(
        line.strip() for line in body.get_text("\n").splitlines() if line.strip()
    )
    if title:
        text = f"{title}\n\n{text}"
    if description and description not in text and len(text) < 600:
        text = f"{text}\n\n简介：{description}"
    if len(text) > max_chars:
        return select_excerpt(text, focus, max_chars)
    return text

#: 抓不动 PDF 时给模型的替代路径。机构公告 PDF 的关键数字常在附注里，
#: 网页转述往往没有；这里只给通用检索方向，不内置任何题目事实。
_PDF_FAILED_HINT = (
    "抓取失败：{url} 是 PDF，但正文没能解析出来（可能是扫描件或加密文件）。\n"
    "改走这两条：1) 用 web_search 搜「{topic}」+ 关键词（如「公告全文」「附注」「数据」），"
    "资讯站 / 社区转述里经常直接带数字；"
    "2) 换官方网页版公告或投资者关系页。"
)


def looks_like_pdf(content_type: str, url: str, head: bytes) -> bool:
    """判断响应是不是 PDF：看 content-type、路径后缀，再看文件头 ``%PDF-``。"""
    if "pdf" in (content_type or "").lower():
        return True
    if (url or "").lower().split("?")[0].endswith(".pdf"):
        return True
    return (head or b"")[:5] == b"%PDF-"


def _fetch_once(client: httpx.Client, url: str, max_chars: int, ua: str, focus: str = ""):
    """用指定 UA 抓一次。返回 (kind, payload)：
    kind=ok → payload 是 "(final_url, text)"；其它 kind → payload 是给模型的提示。
    ``focus`` 是「这页想查什么」，正文过长时用它节选最相关的段落。
    """
    try:
        response = client.get(url, follow_redirects=True, headers={"User-Agent": ua})
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return "status", _status_hint(url, exc)
    except httpx.HTTPError as exc:
        return "net", f"抓取失败：{url} 网络错误（{type(exc).__name__}）。"
    content_type = response.headers.get("content-type", "")
    # 港交所 / 巨潮的公告、券商研报都是 PDF：正文只能靠解析。
    if looks_like_pdf(content_type, str(response.url), response.content[:8]):
        body = pdf_to_text(response.content, max_chars, focus=focus)
        if not body:
            # 文字层是空的：先试扫描件读图兜底，仍不行才给「改搜摘要」的提示。
            scanned = _pdf_image_fallback(response.content)
            if scanned:
                return "ok", (str(response.url), f"URL: {response.url}\n\n{scanned}")
            return "pdf-fail", _PDF_FAILED_HINT.format(url=url, topic=url.split("//")[-1].split("?")[0][:80])
        return "ok", (str(response.url), f"URL: {response.url}\n\n[PDF 正文]\n{body}")
    if "html" not in content_type and "text" not in content_type and content_type:
        return "ctype", f"不支持的内容类型: {content_type}（只抓 html / text / pdf）"
    if looks_like_block_page(response.text):
        return "captcha", _captcha_hint(url, str(response.url))
    body = extract_text(response.text, max_chars, focus=focus)
    meaningful = re.sub(r"\s+", "", body)
    script_count = len(re.findall(r"<script\b", response.text or "", flags=re.IGNORECASE))
    if len(meaningful) < 25 and script_count >= 2:
        # 动态渲染的空壳页：先从内嵌 JSON / meta 里还原正文，再考虑放弃
        recovered = recover_dynamic_text(response.text, limit=max_chars)
        if len(re.sub(r"\s+", "", recovered)) >= 30:
            note = "（页面正文由脚本动态渲染，以下是从内嵌数据里还原的文字，可能不完整）\n"
            return "ok", (str(response.url), note + select_excerpt(recovered, focus, max_chars))
        return "shell", (
            f"抓取到的页面几乎没有正文（{len(body)} 字符，含 {script_count} 段脚本，"
            "是 JS 动态渲染的空壳页）。正文可能在转载页里。"
        )
    return "ok", (str(response.url), body)


def _render_fallback(url: str, via: str) -> str:
    """静态 HTML 是空壳页时，用无头浏览器渲染页面，抽正文 / 截图读图兜底。

    问答社区主页、数据面板、SPA 的正文靠 JS 异步渲染，``extract_text`` 抽出来是
    空的。这里真正执行 JS 渲染后：优先取渲染后的 DOM 文本；文本仍少但截到了图
    且注入了视觉读图函数，就截图发给模型读。两者都没有则返回空串，由调用方
    走搜索降级。
    """
    from .render import RenderResult, render_page, vision_available, _vision

    result: RenderResult = render_page(url)
    if not result.ok:
        return ""
    # 优先用渲染后的 DOM 文本：比截图读图更省 token，也更快。
    # 渲染出的正文哪怕只有一句关键信息（如「回答数 1.2 万」）也是有效证据，
    # 阈值放低到「有实质内容」即可，不必凑满 30 字。
    text = " ".join((result.text or "").split())
    meaningful = re.sub(r"\s+", "", text)
    if len(meaningful) >= 8:
        note = "（页面正文靠 JS 动态渲染，以下是从无头浏览器渲染后的页面里抽取的文字）\n"
        return note + text
    # DOM 文本几乎为空，但截图可用 + 有视觉能力 → 读图
    if result.image_png and vision_available() and _vision is not None:
        try:
            description = _vision(result.image_png)
            if description and description.strip():
                return (
                    "（页面正文靠 JS 动态渲染，且渲染后的文本不足，"
                    "以下是从渲染截图里读出的内容）\n" + description.strip()
                )
        except Exception:  # noqa: BLE001 - 读图失败就走最后的降级
            pass
    return ""


def _pdf_image_fallback(data: bytes, max_pages: int = 3) -> str:
    """扫描件 / 图片型 PDF（没有文字层）的读图兜底：把前几页渲染成图交给视觉模型读。

    pypdf 抽文字层对扫描件返回空串，但答案其实「写在」扫描出来的图像里。
    用 pymupdf(fitz) 把 PDF 页渲染成 PNG，交给注入的视觉读图函数读成文字。
    缺 fitz / 没注入视觉能力 / 读图失败都返回空串，调用方继续走搜索降级。
    """
    from .render import vision_available, _vision

    if not vision_available() or _vision is None:
        return ""
    try:
        import fitz  # pymupdf
    except ImportError:  # pragma: no cover - 环境里没装 pymupdf
        return ""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001 - 损坏的 PDF
        return ""
    parts: list[str] = []
    try:
        for index in range(min(len(doc), max_pages)):
            page = doc[index]
            pix = page.get_pixmap(dpi=140)  # 140dpi 足够 OCR/视觉读清数字，又不撑爆
            png = pix.tobytes("png")
            try:
                text = _vision(png)
            except Exception:  # noqa: BLE001
                continue
            if text and text.strip():
                parts.append(f"第 {index + 1} 页：{text.strip()}")
    finally:
        doc.close()
    if not parts:
        return ""
    return "（该 PDF 是扫描件/图片型，无文字层；以下是从渲染出的页面图像里读出的内容）\n" + "\n".join(parts)


def _search_fallback(search_client: httpx.Client, url: str, via: str) -> str:
    """抓取全部失败时的泛化兜底：用 URL 派生的主题词搜索，把摘要当正文回灌。

    这是对抗人机验证 / 登录墙 / 反爬的最后一招——抓不到原文时，搜索引擎的
    摘要里常常就写着答案。``via`` 是模型可选的「这页在查什么」，优先用它。
    """
    from urllib.parse import parse_qs, unquote, urlparse

    parsed = urlparse(url)
    host = parsed.netloc.lower()
    # 常见反爬站的域名 → 主题来源提示（泛化映射，不含任何题目实体）
    _HOST_TOPIC = {
        "zhihu.com": "知乎",
        "xueqiu.com": "雪球",
        "baijiahao.baidu.com": "百家号",
        "weibo.com": "微博",
        "baike.baidu.com": "百度百科",
    }
    topic = via.strip()
    if not topic:
        # 从 URL 里找 query 参数（?q= / ?word= / ?wd= / ?keyword=）或路径尾段
        for key in ("q", "word", "wd", "keyword", "query"):
            value = parse_qs(parsed.query).get(key)
            if value:
                topic = unquote(value[0])
                break
        if not topic:
            slug = [s for s in parsed.path.split("/") if s][-1:] or []
            topic = unquote(slug[0])[:40] if slug else ""
        if not topic:
            topic = _HOST_TOPIC.get(host, host)
    # 尽量还原自然语言主题：中文站点名 + 主题词
    site_hint = _HOST_TOPIC.get(host, "")
    query = f"{site_hint} {topic}".strip()[:80]
    try:
        from .web_search import search as _web_search

        return _web_search(search_client, query, limit=8)
    except Exception as exc:  # noqa: BLE001
        return f"自动降级搜索也失败了（{type(exc).__name__}）。请换一个可访问的来源重试。"


def fetch_page(
    client: httpx.Client,
    url: str,
    max_chars: int = 6000,
    include_images: bool = False,
    search_client: "httpx.Client | None" = None,
    via: str = "",
) -> str:
    """抓取 URL 正文；反爬失败时多 UA 重试，仍失败则自动降级到搜索摘要。

    ``via`` 可选：告诉工具「这页想查什么」，抓取失败时用它做降级搜索的关键词。
    ``search_client`` 可选：注入后才会启用降级搜索（插件 apply 里会传）。
    """
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("url 必须以 http:// 或 https:// 开头")

    first_hint = ""
    rendered_once = False  # 渲染兜底只试一次，避免每个 UA 都重启浏览器浪费几秒
    for ua in (USER_AGENT, *_FALLBACK_UAS):
        kind, payload = _fetch_once(client, url, max_chars, ua, focus=via)
        if kind == "ok":
            final_url, body = payload
            text = f"URL: {final_url}\n\n{body}"
            if include_images:
                try:
                    images = extract_images(client.get(url, headers={"User-Agent": ua}).text, final_url, 12)
                    if images:
                        text += "\n\n页面图片候选:\n" + "\n".join(f"- {src}" for src in images)
                except Exception:  # noqa: BLE001 - 图片是增强，失败不影响正文
                    pass
            return text
        # 空壳页（JS 动态渲染）或 403/验证码（反爬）：纯 HTTP 拿不到正文，改用
        # 无头浏览器渲染兜底——它带真实浏览器指纹，常能绕过知乎/雪球这类 403。
        # 渲染成功（拿到 DOM 文本或读图结果）就立即返回；渲染只试一次，失败仍换 UA。
        if kind in ("shell", "status", "captcha") and not rendered_once:
            rendered_once = True
            rendered = _render_fallback(url, via)
            if rendered:
                return f"URL: {url}\n\n{rendered}"
        if not first_hint:
            first_hint = f"[{kind}] {payload}"
        # 内容类型不支持是确定性错误，换 UA 也无意义，按原契约抛错
        if kind == "ctype":
            raise ValueError(payload)

    # 所有 UA 都失败：有 search_client 就自动降级到搜索摘要
    if search_client is not None:
        fallback = _search_fallback(search_client, url, via)
        return (
            f"直接抓取失败（{first_hint[:160]}）。\n"
            "已自动改用搜索摘要作为该页内容的替代——以下是搜索结果，"
            "其中的数字 / 结论可直接用于作答：\n\n" + fallback
        )
    return first_hint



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
            verify=tls_verify(),
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        ctx.on_dispose(client.close)
        default_chars = int(ctx.get_config("max_chars", 6000))

        # 降级搜索共用一个 client（同一代理 / CA），从配置里能拿到就建一个。
        # 测试注入 client 时不一定配 search client，此时不启用自动降级。
        search_client = ctx.get_config("search_client")
        if search_client is None and not ctx.get_config("client"):
            search_client = httpx.Client(
                timeout=float(ctx.get_config("timeout", 25)),
                follow_redirects=True,
                proxy=proxy,
                verify=tls_verify(),
                headers={"User-Agent": MOBILE_UA_FALLBACK, "Accept-Language": "zh-CN,zh;q=0.9"},
            )
            ctx.on_dispose(search_client.close)

        @ctx.tool(
            name="web_fetch",
            description=(
                "抓取网页正文（去脚本/导航）；PDF 直接抽文字层，页数多时按 via 节选相关段落。"
                "遇到知乎/雪球等反爬站会自动换 UA 重试，仍失败会自动改用搜索摘要作答。"
                "动态页面（正文靠 JS 渲染）会自动用无头浏览器渲染后抽取文字；"
                "扫描件 PDF（无文字层）会自动渲染成图读内容。"
                "via 填「这页想查什么」：正文过长时用它选最相关的段落，抓取失败时还用于降级搜索。"
                "需要页面配图时把 include_images 设为 true。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "要抓取的完整网址，http(s):// 开头"},
                    "max_chars": {"type": "integer", "description": "正文最大字符数，默认 6000"},
                    "include_images": {"type": "boolean", "description": "是否附上页面图片地址，默认 false"},
                    "via": {"type": "string", "description": "这页想查的属性（如「页面里的日期」「某主体的回答数」），抓取失败时用于自动降级搜索"},
                },
                "required": ["url"],
            },
        )
        def web_fetch(
            url: str, max_chars: int = 0, include_images: bool = False, via: str = ""
        ) -> str:
            return fetch_page(
                client, url, max_chars or default_chars, include_images,
                search_client=search_client, via=via,
            )


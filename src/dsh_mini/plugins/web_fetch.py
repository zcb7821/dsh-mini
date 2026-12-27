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
    "set_tavily_extract",
    "tavily_extract_available",
    "tavily_extract_page",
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

#: 云端抓取函数：输入 (url, max_chars, via)，输出给模型的正文文本；不可用/失败返回空串。
#: 由 web_firecrawl 插件在装载时注入（配了 FIRECRAWL_API_KEY 才有）。模块级可变状态，
#: web_fetch 在「运行时」读取，与 render.set_vision 的注入模式一致。
_firecrawl_scrape = None


def set_firecrawl_scrape(fn) -> None:
    """注入 / 移除 Firecrawl 云端抓取能力（可选增强，不配 key 时保持 None）。"""
    global _firecrawl_scrape
    _firecrawl_scrape = fn


def firecrawl_available() -> bool:
    return _firecrawl_scrape is not None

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


def _json_to_text(data: object, focus: str = "", max_chars: int = 6000) -> str:
    """把 JSON API 响应压成模型可读的紧凑文本。

    普通 JSON 直接紧凑序列化；DbNomics（IMF WEO / World Bank 等镜像）的
    series.docs 则按「序列名 | 2019=... 2021=... | 变化率」逐行输出。
    对时间序列，如果 focus 里点到了两个年份，就顺手算出按本币/原始单位的
    百分比变化，避免模型看到一堆数字后靠「规模最大」猜。
    """
    try:
        docs = data["series"]["docs"] if isinstance(data, dict) else None  # type: ignore[index]
    except Exception:
        docs = None
    if isinstance(docs, list) and docs:
        wanted = list(dict.fromkeys(re.findall(r"\b(?:19|20)\d{2}\b", focus or "")))
        lines: list[str] = []
        for doc in docs[:40]:
            if not isinstance(doc, dict):
                continue
            periods = [str(p) for p in (doc.get("period") or [])]
            values = list(doc.get("value") or [])
            if not periods or len(periods) != len(values):
                continue
            pairs = dict(zip(periods, values))
            picked = [y for y in wanted if y in pairs][:4]
            if not picked:
                picked = periods[-12:]
            parts = []
            for y in picked:
                v = pairs.get(y)
                parts.append(f"{y}={v}")
            line = (
                f"- {doc.get('series_code') or doc.get('series_name') or 'series'}"
                f" | {doc.get('series_name') or ''} | " + ", ".join(parts)
            )
            if len(picked) >= 2:
                try:
                    a = float(pairs[picked[0]])
                    b = float(pairs[picked[-1]])
                    if a != 0:
                        line += f" | change {picked[0]}->{picked[-1]} = {(b - a) / abs(a) * 100:.2f}%"
                except Exception:
                    pass
            lines.append(line)
        if lines:
            header = f"[时间序列 API，共 {len(docs)} 个序列；同一时期可直接比较 change%]\n"
            text = header + "\n".join(lines)
            return text[:max_chars]
    if isinstance(data, (dict, list)):
        try:
            flat = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        except Exception:
            flat = str(data)
    else:
        flat = str(data)
    if len(flat) <= max_chars:
        return flat
    return flat[: max(0, max_chars - 60)] + f"\n…（JSON 共 {len(flat)} 字符，已截断；可加 focus 或换更小的 API 查询）"


def _fetch_once(client: httpx.Client, url: str, max_chars: int, ua: str, focus: str = ""):
    """用指定 UA 抓一次。返回 (kind, payload)：
    kind=ok → payload 是 "(final_url, text)"；其它 kind → payload 是给模型的提示。
    ``focus`` 是「这页想查什么」，正文过长时用它节选最相关的段落。
    """
    try:
        # IMF DataMapper 等 API 会对浏览器 UA 返回 403，却允许 curl/httpx UA；
        # 对明显的 API/JSON 地址改用非浏览器 UA，避免把可用 JSON 误判成反爬。
        api_like = bool(re.search(
            r"/api/|^https?://api\.|datamapper/api|/v\d+/|\.json(?:[?#]|$)", url or "", re.IGNORECASE
        ))
        request_ua = "python-httpx/0.28" if api_like else ua
        response = client.get(url, follow_redirects=True, headers={"User-Agent": request_ua})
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
    if "json" in (content_type or "").lower() or str(response.url).split("?")[0].lower().endswith(".json"):
        try:
            data = response.json()
            body = _json_to_text(data, focus=focus, max_chars=max_chars)
            return "ok", (str(response.url), f"URL: {response.url}\n\n[JSON API 数据]\n{body}")
        except Exception:
            pass  # 不是合法 JSON，继续按普通文本处理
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


#: 无头浏览器「错误页」也常被 render_page 判成 ok：DOM 里是 Chrome/Edge 的
#: 网络错误提示（「无法访问此页面 / ERR_CONNECTION_TIMED_OUT / 检查代理和防火墙」），
#: 字数足够却被当成有效正文返回，导致后面的 Firecrawl 云端兜底永远轮不到。
#: 识别成空壳交给调用方继续降级，是让云端抓取真正生效的关键。
_BROWSER_ERROR_RE = re.compile(
    r"ERR_[A-Z_]+|net::ERR|无法访问此页面|检查代理和防火墙|检查连接|"
    r"响应时间太长|This site can.t be reached|DNS_PROBE|网页无法访问|"
    r"无法连接到|无网络连接|Access Denied|403 Forbidden",
    re.IGNORECASE,
)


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
    # 浏览器错误页不是正文：返回空串，让 fetch_page 继续走 Firecrawl 云端 / 搜索降级
    if _BROWSER_ERROR_RE.search(text):
        return ""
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


#: Tavily 云端提取（``/extract``）注入点：配了 ``TAVILY_API_KEY`` 时由本插件自己接上。
#: 与 Firecrawl 同属「本机抓不到正文」的最后一道云端兜底：403 / 验证码 / 空壳页
#: 走本机 UA 与无头渲染都失败时，再用云端出口把原文取回来。两个都配时先 Firecrawl
#: 后 Tavily —— 谁有额度谁兜底，全都不可用才退到搜索摘要。
_tavily_extract = None

#: Tavily 侧「额度耗尽 / key 失效」的状态码：命中一次就在本次会话内摘掉这个兜底，
#: 免得每一次抓页失败都白等一次云端往返。
_TAVILY_FATAL_STATUS = frozenset({401, 402, 403, 429, 432})


def set_tavily_extract(fn) -> None:
    """注入 / 移除 Tavily 云端提取能力（可选增强，无 key 或额度耗尽时为 None）。"""
    global _tavily_extract
    _tavily_extract = fn


def tavily_extract_available() -> bool:
    return _tavily_extract is not None


def tavily_extract_page(client: httpx.Client, url: str, max_chars: int = 6000) -> str:
    """调 Tavily ``/extract`` 取页面正文，返回与 ``fetch_page`` 同形的文本。

    失败直接抛异常（由调用方决定是否降级）；额度耗尽 / key 失效会顺手把模块级
    注入点摘掉（``set_tavily_extract(None)``），后续抓页不再尝试这条通道。
    """
    api_key = (os.getenv("TAVILY_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("未配置 TAVILY_API_KEY")
    try:
        response = client.post(
            "https://api.tavily.com/extract",
            json={"api_key": api_key, "urls": [url], "extract_depth": "advanced"},
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        response = getattr(exc, "response", None)
        if getattr(response, "status_code", 0) in _TAVILY_FATAL_STATUS:
            set_tavily_extract(None)
        raise
    data = response.json()
    for page in data.get("results") or []:
        if not isinstance(page, dict):
            continue
        text = " ".join(str(page.get("raw_content") or "").split())
        if not text:
            continue
        if len(text) > max_chars:
            text = text[:max_chars] + f"\n…（原文共 {len(text)} 字符，已截断）"
        return f"URL: {page.get('url') or url}\n\n[Tavily 云端提取]\n{text}"
    raise RuntimeError("Tavily extract 返回空正文")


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

    # Wikipedia 在本机直连常被阻断：优先从本地 2024-09 英文维基快照取全文
    # （由 DSH_WIKI_DB / E:/wiki2024/wiki.sqlite 提供）；无索引时安静走原有抓取。
    if "wikipedia.org/wiki/" in url:
        try:
            from ..core.sources.local_wiki import local_wiki_article, local_wiki_zh_article

            local_text = (
                local_wiki_zh_article(url)
                if "zh.wikipedia.org" in url
                else local_wiki_article(url)
            )
        except Exception:  # noqa: BLE001 - 本地拿不到就退回在线抓取
            local_text = ""
        if local_text:
            body = select_excerpt(local_text, focus=via, max_chars=max_chars)
            label = "中文" if "zh.wikipedia.org" in url else "英文"
            return f"URL: {url}\n\n{body}\n\n（以上正文来自本地 2024-10 {label}维基快照）"

    first_hint = ""
    net_failed = False  # 主 client 走环境变量代理时，代理可能连不上某些内网/高校站
    rendered_once = False  # 渲染兜底只试一次，避免每个 UA 都重启浏览器浪费几秒
    for ua in (USER_AGENT, *_FALLBACK_UAS):
        kind, payload = _fetch_once(client, url, max_chars, ua, focus=via)
        if kind == "net":
            net_failed = True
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

    # 代理连接失败（ConnectError / 连接重置）时，换「不经环境变量代理」的直连
    # client 再抓一次。平台把模型调用限定走代理网关，但网页抓取走同一个 HTTP
    # 代理时常连不到高校/政府等站点；本机直连反而能拿到一手正文。这一步只在
    # 代理确实连不上时触发，成功即返回真实正文，不影响模型调用的代理链路。
    if net_failed:
        direct = httpx.Client(
            timeout=20.0,
            follow_redirects=True,
            trust_env=False,  # 关键：忽略 HTTP(S)_PROXY，直连目标站
            verify=tls_verify(),
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
        )
        try:
            kind, payload = _fetch_once(direct, url, max_chars, USER_AGENT, focus=via)
            if kind == "ok":
                final_url, body = payload
                return f"URL: {final_url}\n\n{body}"
        except Exception:  # noqa: BLE001 - 直连只是额外一次机会，失败继续走云端/搜索降级
            pass
        finally:
            direct.close()

    # 所有 UA + 无头浏览器渲染都失败（403 / 验证码 / 空壳 / 连接重置）：
    # 若注入了 Firecrawl 云端抓取，先用它抓一次——云端代理池常能绕过本机直连
    # 拿不到的英文 / 专业站反爬，把真正的原文正文拿回来（而不是退到搜索摘要）。
    if _firecrawl_scrape is not None:
        try:
            cloud = _firecrawl_scrape(url, max_chars, via)
        except Exception:  # noqa: BLE001 - 云端失败不该让工具崩，继续走搜索降级
            cloud = ""
        if cloud and cloud.strip():
            return (
                f"本地抓取失败（{first_hint[:120]}）。\n"
                "已自动改用 Firecrawl 云端抓取拿到该页正文：\n\n" + cloud
            )

    # Firecrawl 不可用 / 没额度：再试 Tavily /extract（同一道云端兜底，另一家出口）。
    if _tavily_extract is not None:
        try:
            cloud = _tavily_extract(url, max_chars)
        except Exception:  # noqa: BLE001 - 云端失败不该让工具崩，继续走搜索降级
            cloud = ""
        if cloud and cloud.strip():
            return (
                f"本地抓取失败（{first_hint[:120]}）。\n"
                "已自动改用 Tavily 云端提取拿到该页正文：\n\n" + cloud
            )

    # 云端也不可用 / 失败：有 search_client 就自动降级到搜索摘要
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

        # 配了 TAVILY_API_KEY 就把 /extract 接进抓取降级链（与 Firecrawl 同一位置：
        # 本机 UA + 无头渲染都拿不到正文之后）。测试注入 client 时不接，免得联网。
        if not ctx.get_config("client") and (os.getenv("TAVILY_API_KEY") or "").strip():
            set_tavily_extract(lambda url, max_chars: tavily_extract_page(client, url, max_chars))
            ctx.on_dispose(lambda: set_tavily_extract(None))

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

        @ctx.tool(
            name="econ_series",
            description=(
                "查询 IMF WEO / World Bank 等宏观时间序列（DbNomics JSON API），一次返回多国的"
                "原始值并按「末值相对初值的百分比变化」从高到低排序。适合「哪个国家债务/赤字/"
                "GDP/通胀/失业率变化最大」这类数值比较题。"
                "常用 IMF WEO 指标：GGXWDN=一般政府净债务(本币), GGXWDN_NGDP=净债务(%GDP), "
                "GGXWDG=一般政府总债务(本币), GGXWDG_NGDP=总债务(%GDP), NGDPD=GDP(本币), "
                "NGDP_RPCH=实际GDP增速, PCPIPCH=通胀率, LUR=失业率, BCA_NGDPD=经常账户(%GDP)。"
                "subject 可直接填代码，也可填英文指标名（如 general government net debt national currency）。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "指标代码或英文指标名，如 GGXWDN"},
                    "countries": {"type": "string", "description": "逗号分隔的 ISO3 国家代码或英文国名，如 DEU,FRA,JPN 或 Germany,France,Japan"},
                    "start_year": {"type": "integer", "description": "起始年份，如 2019"},
                    "end_year": {"type": "integer", "description": "结束年份，如 2021"},
                    "dataset": {"type": "string", "description": "可选，默认 IMF/WEO:2024-04"},
                },
                "required": ["subject", "countries", "start_year", "end_year"],
            },
        )
        def econ_series(
            subject: str,
            countries: str,
            start_year: int,
            end_year: int,
            dataset: str = "IMF/WEO:2024-04",
        ) -> str:
            return query_econ_series(subject, countries, int(start_year), int(end_year), dataset)


_COUNTRY_ISO3 = {
    "germany": "DEU", "france": "FRA", "spain": "ESP", "belgium": "BEL", "netherlands": "NLD",
    "italy": "ITA", "switzerland": "CHE", "portugal": "PRT", "poland": "POL", "austria": "AUT",
    "ireland": "IRL", "greece": "GRC", "finland": "FIN", "sweden": "SWE", "denmark": "DNK",
    "norway": "NOR", "iceland": "ISL", "united kingdom": "GBR", "uk": "GBR", "britain": "GBR",
    "united states": "USA", "usa": "USA", "us": "USA", "canada": "CAN", "japan": "JPN",
    "china": "CHN", "india": "IND", "south korea": "KOR", "korea": "KOR", "australia": "AUS",
    "new zealand": "NZL", "brazil": "BRA", "mexico": "MEX", "argentina": "ARG", "chile": "CHL",
    "colombia": "COL", "peru": "PER", "russia": "RUS", "turkey": "TUR", "türkiye": "TUR",
    "saudi arabia": "SAU", "united arab emirates": "ARE", "israel": "ISR", "egypt": "EGY",
    "south africa": "ZAF", "nigeria": "NGA", "indonesia": "IDN", "malaysia": "MYS",
    "singapore": "SGP", "thailand": "THA", "vietnam": "VNM", "philippines": "PHL",
    "czech republic": "CZE", "czechia": "CZE", "hungary": "HUN", "romania": "ROU",
    "bulgaria": "BGR", "croatia": "HRV", "slovenia": "SVN", "slovakia": "SVK", "luxembourg": "LUX",
    "estonia": "EST", "latvia": "LVA", "lithuania": "LTU", "malta": "MLT", "cyprus": "CYP",
    "ukraine": "UKR", "taiwan": "TWN", "hong kong": "HKG",
}


def _resolve_weo_subject(subject: str) -> str:
    raw = (subject or "").strip()
    if re.fullmatch(r"[A-Za-z0-9_]+", raw) and len(raw) <= 18 and raw.upper() == raw:
        return raw
    low = raw.lower()
    national = any(k in low for k in ("national currency", "domestic currency", "local currency", "本币"))
    if "net debt" in low or "净债务" in low:
        return "GGXWDN" if national else "GGXWDN_NGDP"
    if "gross debt" in low or "总债务" in low or "债务总额" in low:
        return "GGXWDG" if national else "GGXWDG_NGDP"
    if "real gdp growth" in low or "实际gdp" in low or "经济增长" in low:
        return "NGDP_RPCH"
    if "inflation" in low or "通胀" in low:
        return "PCPIPCH"
    if "unemployment" in low or "失业" in low:
        return "LUR"
    if "current account" in low or "经常账户" in low:
        return "BCA_NGDPD"
    if "gdp" in low or "国内生产总值" in low:
        return "NGDPD"
    return raw.upper()


def query_econ_series(
    subject: str,
    countries: str,
    start_year: int = 2019,
    end_year: int = 2021,
    dataset: str = "IMF/WEO:2024-04",
) -> str:
    """查询 DbNomics 宏观时间序列，返回原始值与末值相对初值的百分比变化排序。"""
    code = _resolve_weo_subject(subject)
    raw_countries = [x.strip() for x in re.split(r"[,;\s]+", countries or "") if x.strip()]
    iso3: list[str] = []
    for item in raw_countries:
        up = item.upper()
        if re.fullmatch(r"[A-Z]{3}", up):
            iso3.append(up)
            continue
        key = item.lower().strip(" .")
        mapped = _COUNTRY_ISO3.get(key)
        if mapped:
            iso3.append(mapped)
    iso3 = list(dict.fromkeys(iso3))[:30]
    if not iso3:
        return "无法识别国家；请传逗号分隔的 ISO3 代码（如 DEU,FRA,CHE）或英文国名。"
    if dataset.startswith("IMF/"):
        dims = json.dumps({"weo-country": iso3, "weo-subject": [code]}, ensure_ascii=False)
        url = f"https://api.db.nomics.world/v22/series/{dataset}"
        params = {"dimensions": dims, "observations": 1, "limit": 50}
    else:
        return "目前 econ_series 只配置了 IMF WEO 数据集（如 IMF/WEO:2024-04）。"
    try:
        with httpx.Client(timeout=25, verify=False, trust_env=False) as hc:
            resp = hc.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception as exc:  # noqa: BLE001
        return f"数据 API 请求失败：{type(exc).__name__}: {exc}"
    docs = ((data.get("series") or {}).get("docs") or []) if isinstance(data, dict) else []
    if not docs:
        return f"未找到序列：subject={code} countries={','.join(iso3)} dataset={dataset}。请核对指标代码或换一个 WEO 数据集。"
    rows: list[tuple[float | None, str]] = []
    for doc in docs:
        periods = [str(p) for p in (doc.get("period") or [])]
        values = list(doc.get("value") or [])
        pairs = dict(zip(periods, values))
        s, e = str(start_year), str(end_year)
        v0, v1 = pairs.get(s), pairs.get(e)
        change = None
        try:
            a, b = float(v0), float(v1)
            change = (b - a) / abs(a) * 100 if a != 0 else None
        except Exception:
            change = None
        years = [str(y) for y in range(int(start_year), int(end_year) + 1)]
        pieces = ", ".join(f"{y}={pairs.get(y)}" for y in years)
        label = doc.get("series_name") or doc.get("series_code") or "series"
        delta_txt = f"{change:.2f}%" if change is not None else "NA"
        rows.append((change, f"{label} | {pieces} | change {s}->{e}: {delta_txt}"))
    rows.sort(key=lambda r: (r[0] is not None, r[0] if r[0] is not None else -1e9), reverse=True)
    lines = [f"指标 {code}，{start_year}->{end_year} 百分比变化（按 change% 降序）："]
    for i, (chg, text) in enumerate(rows, 1):
        mark = "  ← 最高" if i == 1 and chg is not None else ""
        lines.append(f"{i}. {text}{mark}")
    lines.append("计算口径：change% = (end_year 值 - start_year 值) / |start_year 值| × 100。")
    return "\n".join(lines)

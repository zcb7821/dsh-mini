"""附件：把题面里的 ``![附件 1](https://…)`` 真的取下来读一遍。

评测平台的题目长这样（见站点 ``#docs/agent``）::

    请根据附件里的任务索引卡找到发布方的官方返回舱着陆通报。
    ![附件 1](https://bench…/assets/run_xxx/ws-1/0?ticket=…)

图片附件里往往只有一句标题（例如「机构名 / 项目名」），不读图就没法确定题目
问的是哪一件事。而纯文本模型看不见图，所以这里做了三件事：

1. 解析题面里的 Markdown 图片 / 附件链接，把带签名的链接从题面换回 ``[附件 N]``
   （平台要求轨迹里省略 ticket）；
2. 用 httpx 把附件下载到本题工作目录（图片二进制、文本文件直接读内容）；
3. 交给模型做**一次**视觉调用，把图里的文字读成纯文本，拼回题面。

第 3 步失败（模型不支持图片、网络抖动）时只降级、不报错：题面里会写明
「附件没读出来」，让 agent 靠题面线索继续检索，而不是直接拒答。
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

import httpx

__all__ = [
    "Attachment",
    "FetchedAttachment",
    "IMAGE_MEDIA_TYPES",
    "VISION_PROMPT",
    "describe_assets",
    "fetch_attachment",
    "parse_attachments",
    "prepare_question",
]

#: 与 headless 里的 ``_MD_LINK`` 同一套写法：``![附件 1](https://…)`` / ``[附件 2](https://…)``
MD_LINK = re.compile(r"(!?)\[([^\]\n]{0,80})\]\(((?:[^()\n]|\([^()\n]*\))*)\)")

#: 这些标签的普通链接也当附件处理（纯外链仍留在题面里给 web_fetch 用）
_ATTACHMENT_LABELS = ("附件", "attachment", "file", "文件", "附图")

IMAGE_MEDIA_TYPES = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif", "image/bmp")

#: 文本类附件（csv/json/表格导出）直接读内容塞进题面
TEXT_MEDIA_TYPES = ("application/json", "text/plain", "text/csv", "text/markdown", "text/html")

#: 单张图片上限，超了就只留文件名不提内容（免得把上下文撑爆）
MAX_IMAGE_BYTES = 8 * 1024 * 1024

#: 文本附件塞进题面的最大字符数
MAX_TEXT_CHARS = 4000

#: 视觉调用统一的提问方式：只要求读图，不许它顺手答题（答题交给主循环）
VISION_PROMPT = (
    "请把这张图里能看到的文字**逐字**读出来（保留原始大小写、数字和标点），"
    "并说明它是什么（例如标题卡、截图、表格、海报）。"
    "如果图里有**多个同类物体**（骰子、色子、球、点、方块、骰子点数等），"
    "要明确数出它们的**个数**，并逐个报出每个物体上能看到的点数 / 数字 / 标记。"
    "只描述图里出现的内容，不要补充图外的知识，不要回答问题。"
)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class Attachment:
    """题面里的一个附件：``![附件 1](url)`` 里的编号、链接与「是不是图片」。"""

    index: int
    label: str
    url: str
    is_image: bool

    @property
    def tag(self) -> str:
        """题面里回填的占位符：``[附件 1]``。"""
        return f"[{self.label or f'附件 {self.index}'}]"


@dataclass(frozen=True)
class FetchedAttachment:
    """下载结果：媒体类型、原始字节、落盘位置（可能为 None）。"""

    attachment: Attachment
    media_type: str
    body: bytes
    path: Optional[Path] = None

    @property
    def is_image(self) -> bool:
        return self.attachment.is_image or self.media_type in IMAGE_MEDIA_TYPES

    @property
    def is_text(self) -> bool:
        return self.media_type in TEXT_MEDIA_TYPES or self.media_type.startswith("text/")

    @property
    def size_text(self) -> str:
        size = len(self.body)
        if size < 1024:
            return f"{size} B"
        if size < 1024 * 1024:
            return f"{size / 1024:.1f} KB"
        return f"{size / (1024 * 1024):.1f} MB"

    def data_url(self) -> str:
        """``data:image/png;base64,…``：视觉接口接受的最省事写法。"""
        return f"data:{self.media_type};base64,{base64.b64encode(self.body).decode('ascii')}"

    def text(self, limit: int = MAX_TEXT_CHARS) -> str:
        raw = self.body.decode("utf-8", "replace")
        if len(raw) > limit:
            return raw[:limit] + f"\n…（已截断，原始长度 {len(raw)} 字符）"
        return raw


def _is_attachment(emphasis: str, label: str) -> bool:
    """判断该不该当附件：图片语法一律算，普通链接只认「附件 / file」这类标签。"""
    if emphasis == "!":
        return True
    lowered = (label or "").lower()
    return any(word in lowered for word in _ATTACHMENT_LABELS)


def parse_attachments(text: str) -> tuple[str, list[Attachment]]:
    """把题面里的附件链接挑出来，返回 ``(抹掉链接的题面, 附件列表)``。

    只认 ``http(s)://``；本地路径（``file://``）与相对链接原样留在题面里，
    免得把用户给的示例链接也当附件下载。
    """
    attachments: list[Attachment] = []

    def substitute(match: re.Match[str]) -> str:
        emphasis, label, url = match.group(1), match.group(2), match.group(3).strip()
        if not url.lower().startswith(("http://", "https://")) or not _is_attachment(emphasis, label):
            return match.group(0)
        attachments.append(
            Attachment(index=len(attachments) + 1, label=label, url=url, is_image=emphasis == "!")
        )
        return attachments[-1].tag

    return MD_LINK.sub(substitute, text or ""), attachments


def _file_name(fetched: Attachment, suffix: str) -> str:
    """落盘用的文件名：``1-附件1.png`` 这种，编号在前方便对着题面看。"""
    label = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", fetched.label or "附件").strip("_") or "附件"
    return f"{fetched.index}-{label}{suffix}"


_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "application/json": ".json",
    "text/csv": ".csv",
    "text/markdown": ".md",
    "text/html": ".html",
    "text/plain": ".txt",
}


def fetch_attachment(
    attachment: Attachment,
    client: Optional[httpx.Client] = None,
    directory: Optional[Path] = None,
    timeout: float = 20.0,
) -> FetchedAttachment:
    """下载一个附件；给了 ``directory`` 就顺手落盘（产物目录里能复查）。"""
    owned = client is None
    http = client or httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )
    try:
        response = http.get(attachment.url, follow_redirects=True)
        response.raise_for_status()
        body = response.content
        media_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
    finally:
        if owned:
            http.close()

    if not media_type:
        media_type = "image/png" if attachment.is_image else "application/octet-stream"

    path: Optional[Path] = None
    if directory is not None:
        suffix = _SUFFIX.get(media_type, ".bin")
        target = Path(directory) / _file_name(attachment, suffix)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
            path = target
        except OSError:
            path = None
    return FetchedAttachment(attachment=attachment, media_type=media_type, body=body, path=path)


def describe_assets(
    llm: Any,
    images: Sequence[FetchedAttachment],
    prompt: str = VISION_PROMPT,
    max_chars: int = 2000,
) -> str:
    """把图片附件交给模型读一遍，返回纯文本描述；模型不支持图片就抛异常，由调用方降级。"""
    if not images:
        return ""
    content: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": prompt if len(images) == 1 else f"下面有 {len(images)} 张图，请分别按「第 1 张 / 第 2 张…」逐张说明。\n{prompt}",
        }
    ]
    for image in images:
        content.append({"type": "image_url", "image_url": {"url": image.data_url()}})

    response = llm.chat([{"role": "user", "content": content}])
    text = (getattr(response, "content", "") or "").strip()
    if len(text) > max_chars:
        text = text[:max_chars] + "…"
    return text


def _attachment_note(fetched: FetchedAttachment) -> str:
    """一个附件在题面里的说明：类型、大小、落盘位置；图片的文字见下方读图结果。"""
    where = f"，本地文件 {fetched.path.name}" if fetched.path is not None else ""
    head = f"附件 {fetched.attachment.index}（{fetched.media_type}，{fetched.size_text}{where}）"
    if fetched.is_image:
        return f"{head}：图片"
    if fetched.is_text:
        return f"{head}的内容：\n{fetched.text()}"
    return f"{head}：二进制文件，无法直接阅读；请根据题面线索继续检索。"


def prepare_question(
    llm: Any,
    question: str,
    directory: Optional[Path] = None,
    client: Optional[httpx.Client] = None,
    fetch: Optional[Callable[[Attachment], FetchedAttachment]] = None,
    timeout: float = 20.0,
) -> str:
    """把附件读成文字拼回题面；没有附件就原样返回。

    ``fetch`` 仅供测试注入（默认用 :func:`fetch_attachment` 走网络）。
    ``llm`` 为 None 时跳过视觉调用，只写「拿到了附件但没读」的说明。
    """
    text, attachments = parse_attachments(question)
    if not attachments:
        return question

    def default_fetch(attachment: Attachment) -> FetchedAttachment:
        return fetch_attachment(attachment, client=client, directory=directory, timeout=timeout)

    get = fetch or default_fetch
    fetched: list[FetchedAttachment] = []
    failures: list[str] = []
    for attachment in attachments:
        try:
            fetched.append(get(attachment))
        except Exception as exc:  # noqa: BLE001 - 附件下载失败不该让整题崩掉
            failures.append(f"{attachment.tag} 下载失败：{type(exc).__name__}: {exc}")

    images = [item for item in fetched if item.is_image and len(item.body) <= MAX_IMAGE_BYTES]

    transcription = ""
    if images and llm is not None:
        try:
            transcription = describe_assets(llm, images)
        except Exception:  # noqa: BLE001 - 模型不支持图片时就当没读出来
            transcription = ""

    lines = [text.strip(), "", f"【本题附件】共 {len(attachments)} 个，带签名的下载链接已隐藏。"]
    for item in fetched:
        if item.is_image and len(item.body) > MAX_IMAGE_BYTES:
            lines.append(
                f"附件 {item.attachment.index}（{item.media_type}，{item.size_text}）太大，"
                "没有提交给视觉模型；请根据题面线索继续检索。"
            )
            continue
        lines.append(_attachment_note(item))
    if images:
        block = transcription or "（视觉模型没能读出附件图片；请根据题面线索继续检索，不要因为看不到附件就拒答）"
        lines.extend(["", "【附件图片的读图结果】", block])
    lines.extend(failures)
    return "\n".join(line for line in lines if line is not None).strip()

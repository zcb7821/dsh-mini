"""附件处理用例：平台题目里的 ``![附件 1](https://…?ticket=…)`` 要真的被读进来。

锁住四件事：

1. 哪些链接算附件（图片语法 / 「附件」标签），哪些只是普通外链；
2. 题面里的带签名链接必须被换成 ``[附件 N]``（轨迹里不能留 ticket）；
3. 图片附件走一次视觉调用，读出的文字拼回题面；
4. 视觉调用失败 / 下载失败时只降级，不抛异常、不拒答。
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from dsh_mini.core.attachments import (
    Attachment,
    FetchedAttachment,
    fetch_attachment,
    parse_attachments,
    prepare_question,
)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
TICKET = "https://bench.example/assets/run_1/ws-1/0?ticket=SECRET123"


class _Reply:
    def __init__(self, content: str) -> None:
        self.content = content


class _FakeModel:
    """只实现 ``chat(messages)``：把收到的消息存下来，返回固定文本。"""

    def __init__(self, content: str = "UNESCO WORLD HERITAGE CENTRE\nBeijing Central Axis", boom: bool = False) -> None:
        self.content = content
        self.boom = boom
        self.seen: list[list[dict]] = []

    def chat(self, messages, tools=None):  # noqa: ANN001 - 与 DeepSeekModel.chat 同签名
        self.seen.append(list(messages))
        if self.boom:
            raise RuntimeError("model does not support image input")
        return _Reply(self.content)


def _rich_image() -> Attachment:
    return Attachment(index=1, label="附件 1", url=TICKET, is_image=True)


def _fetched_image(path: Path | None = None) -> FetchedAttachment:
    return FetchedAttachment(attachment=_rich_image(), media_type="image/png", body=PNG, path=path)

def test_parse_collects_image_and_labelled_links():
    text = (
        "请根据附件里的任务索引卡回答。\n"
        "![附件 1](https://bench.example/assets/a.png?ticket=SECRET123)\n"
        "[附件 2](https://bench.example/assets/b.csv?ticket=SECRET123)\n"
        "参考 https://example.org/ordinary"
    )

    scrubbed, attachments = parse_attachments(text)

    assert [item.index for item in attachments] == [1, 2]
    assert [item.is_image for item in attachments] == [True, False]
    assert "SECRET123" not in scrubbed
    assert "[附件 1]" in scrubbed and "[附件 2]" in scrubbed
    assert "https://example.org/ordinary" in scrubbed  # 普通外链不算附件


def test_parse_ignores_local_and_relative_links():
    scrubbed, attachments = parse_attachments("看图 ![附件 1](./local.png) 和 [附件 2](file:///C:/a.csv)")

    assert attachments == []
    assert "local.png" in scrubbed and "file:///C:/a.csv" in scrubbed


def test_prepare_question_without_attachments_returns_text():
    question = "牛来是什么梗"

    assert prepare_question(None, question) == question


def test_prepare_question_reads_image_with_vision_model(tmp_path):
    """图片附件要真的发进视觉调用，读出来的文字再拼回题面。"""
    model = _FakeModel()
    question = f"请根据索引图作答。\n![附件 1]({TICKET})"

    result = prepare_question(
        model,
        question,
        directory=tmp_path,
        fetch=lambda attachment: _fetched_image(tmp_path / "1-附件 1.png"),
    )

    assert "Beijing Central Axis" in result
    assert "SECRET123" not in result  # 带签名的链接不能留在题面
    assert "[附件 1]" in result

    parts = model.seen[0][-1]["content"]
    assert parts[0]["type"] == "text"
    assert parts[-1]["type"] == "image_url"
    assert parts[-1]["image_url"]["url"].startswith("data:image/png;base64,")


def test_prepare_question_degrades_when_vision_fails(tmp_path):
    """模型不支持图片时只降级：题面里写明没读出来，不抛异常、不拒答。"""
    model = _FakeModel(boom=True)
    question = f"请根据附件作答。\n![附件 1]({TICKET})"

    result = prepare_question(model, question, fetch=lambda attachment: _fetched_image())

    assert "视觉模型没能读出" in result
    assert "继续检索" in result
    assert "SECRET123" not in result


def test_prepare_question_reports_download_failure():
    def boom(attachment):
        raise RuntimeError("HTTP 403")

    result = prepare_question(None, f"请根据附件作答。\n![附件 1]({TICKET})", fetch=boom)

    assert "下载失败" in result
    assert "HTTP 403" in result
    assert "SECRET123" not in result


def test_prepare_question_inlines_text_attachment():
    text_attachment = Attachment(index=2, label="附件 2", url=TICKET, is_image=False)
    fetched = FetchedAttachment(
        attachment=text_attachment,
        media_type="text/csv",
        body="date,time\n2023-09-24,08:52".encode("utf-8"),
    )

    result = prepare_question(None, f"[附件 2]({TICKET})", fetch=lambda attachment: fetched)

    assert "2023-09-24,08:52" in result


def test_fetch_attachment_reads_content_type_and_saves_file(tmp_path):
    def handler(request):  # noqa: ANN001 - httpx.MockTransport 的回调
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetched = fetch_attachment(_rich_image(), client=client, directory=tmp_path)

    assert fetched.media_type == "image/png"
    assert fetched.is_image and not fetched.is_text
    assert fetched.path is not None
    assert fetched.path.read_bytes() == PNG
    assert fetched.path.name.startswith("1-")


def test_fetch_attachment_detects_text_media_type(tmp_path):
    def handler(request):  # noqa: ANN001
        return httpx.Response(200, headers={"content-type": "text/csv; charset=utf-8"}, content=b"a,b\n1,2")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        fetched = fetch_attachment(_rich_image(), client=client, directory=tmp_path)

    assert fetched.media_type == "text/csv"
    assert fetched.is_text
    assert fetched.path is not None and fetched.path.suffix == ".csv"


def test_fetch_attachment_raises_on_http_error():
    def handler(request):  # noqa: ANN001
        return httpx.Response(403, content=b"nope")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            fetch_attachment(_rich_image(), client=client)

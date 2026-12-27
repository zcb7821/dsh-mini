"""Dove's Guide 结构化读取测试（全程不联网，用 httpx.MockTransport）。"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from dsh_mini.core import sources as sources_pkg
from dsh_mini.core.evidence_agent import EvidenceAgent
from dsh_mini.core.sources import dove as dove_mod

DOVE_CSV = (
    "TowerID,RingID,RingType,Place,Place2,Dedicn,County,Country,TowerBase,NG,Bells,Wt,Note\n"
    "10180,181,Full-circle ring,Arundel,Arundel Castle,Chapel of Our Lady,"
    "West Sussex,England,7650,TQ018072,3,575,C#\n"
    "99999,999,Full-circle ring,Elsewhere,Somewhere,Saint Nobody,Nowhere,England,1,AA000000,1,100,D\n"
)

FRAMES_CSV = (
    "Frame ID,Tower ID,Frame Number,Frame Date,Materials,Maker,Trusses,Layout,Resultant Layout\n"
    "7840,10180,2,2023,steel,Nicholson Engineering Ltd,8.1.B.a,1,\n"
    "7841,10180,1,2023,steel,Nicholson Engineering Ltd,8.1.B.a,2.X1,\n"
    "5555,99999,1,1900,timber,Someone,6.A,3.X,\n"
)

TOWER_HTML = (
    "<html><body><h1>Arundel, West Sussex, Chapel of Our Lady, Arundel Castle</h1>"
    "<p>Dove tower ID 10180</p><table><tr><td class='nowrap'>2</td><td>2</td>"
    "<td>2023</td><td>Steel</td><td>Nicholson Engineering Ltd</td><td>8.1.B.a</td>"
    "<td>1</td></tr></table></body></html>"
)

LOG_HTML = (
    "<html><body><table>"
    "<tr><td class='nowrap'>5 Sep 2009</td><td>1-3: turning, frame id added</td>"
    "<td>Rod Bickerton <span class='label'>via</span> 00008070</td></tr>"
    "</table></body></html>"
)


@pytest.fixture(autouse=True)
def _clear_csv_cache():
    """模块级 CSV 缓存不能串到别的测试（否则 MockTransport 的数据会被复用）。"""
    dove_mod._CSV_CACHE.clear()
    yield
    dove_mod._CSV_CACHE.clear()


def _mock_dove_client(seen: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        path = request.url.path
        if path == "/dove.csv":
            return httpx.Response(200, text=DOVE_CSV, request=request)
        if path == "/frames.csv":
            return httpx.Response(200, text=FRAMES_CSV, request=request)
        if path == "/tower/10180":
            return httpx.Response(200, text=TOWER_HTML, request=request)
        if path == "/updates.php":
            return httpx.Response(200, text=LOG_HTML, request=request)
        return httpx.Response(404, text="", request=request)

    return httpx.Client(transport=httpx.MockTransport(handler),
                        base_url="https://dove.cccbr.org.uk")


def test_dove_evidence_reads_full_log_and_frame_layout(monkeypatch):
    """题面点名 Dove's Guide 时，证据里必须同时有 2009 更新日志行和钟架 Layout。"""
    seen: list[str] = []
    monkeypatch.setattr(dove_mod, "_client", lambda: _mock_dove_client(seen))
    question = (
        "在 Dove’s Guide 中找到英格兰 Arundel Castle 的 Chapel of Our Lady。"
        "2009 年，有人给这里的 1 至 3 号钟补录了钟架编号。请查出这次更新的日期，"
        "并原样抄录该行的 Source 字段。"
    )
    text = dove_mod.dove_evidence(question)
    assert text is not None
    assert "TowerID=10180" in text
    assert "Rod Bickerton" in text and "5 Sep 2009" in text
    assert "Layout=2.X1" in text
    # 完整日志页（不是页面上默认显示的那几条）必须被访问到
    assert any("updates.php" in url and "tower=10180" in url for url in seen)


def test_dove_evidence_returns_none_without_place_match(monkeypatch):
    """地名匹配不足（题面没有英文地名）时返回 None，主流程照常走检索。"""
    monkeypatch.setattr(dove_mod, "_client", lambda: _mock_dove_client([]))
    assert dove_mod.dove_evidence("在 Dove’s Guide 里查一下这座钟塔") is None


def test_dove_pattern_only_matches_dove_questions():
    assert dove_mod.DOVE_PATTERN.search("在 Dove’s Guide 中找到英格兰 Arundel Castle")
    assert dove_mod.DOVE_PATTERN.search("dove.cccbr.org.uk 上这座塔的 Layout")
    assert not dove_mod.DOVE_PATTERN.search("抖音上密子君的年龄")
    assert sources_pkg.DOVE_PATTERN is dove_mod.DOVE_PATTERN


class _NoTools:
    def __contains__(self, name: str) -> bool:
        return name in ("web_search", "web_fetch")

    def execute(self, name: str, arguments: dict) -> SimpleNamespace:  # pragma: no cover
        return SimpleNamespace(content="")


def test_structured_source_skips_ordinary_questions(monkeypatch):
    """普通题面不触发结构化读取：连网络函数都不该被调用。"""
    def boom(question: str):  # pragma: no cover - 被调用即失败
        raise AssertionError("dove_evidence 不该被调用")

    monkeypatch.setattr("dsh_mini.core.evidence_agent.dove_evidence", boom)
    agent = EvidenceAgent(object(), _NoTools(), budget_seconds=120.0)
    assert agent._structured_source("抖音上密子君的年龄是多少") == ""


def test_structured_source_feeds_evidence_and_records_stage(monkeypatch):
    """命中时返回结构化证据，并留一条 source 阶段记录。"""
    monkeypatch.setattr("dsh_mini.core.evidence_agent.dove_evidence",
                        lambda question: "【Dove's Guide 结构化数据】Layout=2.X1")
    agent = EvidenceAgent(object(), _NoTools(), budget_seconds=120.0)
    text = agent._structured_source("在 Dove’s Guide 中找到英格兰 Arundel Castle 的钟塔")
    assert "Layout=2.X1" in text
    assert any(stage["name"] == "source" and stage["ok"] for stage in agent.stages)

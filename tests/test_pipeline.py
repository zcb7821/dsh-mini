"""流水线核心 v2 的单元测试：阶段编排、英文角度、降级与超时不阻塞。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from dsh_mini.core.evidence_agent import EvidenceAgent
from dsh_mini.core.pipeline import ResearchPipeline
from dsh_mini.core.tools.base import Tool
from dsh_mini.core.tools.registry import ToolRegistry


class ScriptedModel:
    """按序返回预设回复的假模型，记录每次调用的消息。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[list[dict]] = []

    def chat(self, messages, temperature=None):
        self.calls.append(list(messages))
        if not self.replies:
            return SimpleNamespace(content="")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(content=reply)


def _tools(search_log=None, fetch_log=None, search_reply="", fetch_reply="", slow=False):
    registry = ToolRegistry()

    def do_search(query: str, limit: int = 5) -> str:
        if search_log is not None:
            search_log.append(query)
        if slow and "慢" in query:
            time.sleep(3)
        return search_reply or (
            f"搜索后端: test，共 2 条结果\n"
            f"1. 结果标题\n   https://example.com/a\n   摘要里写着 42 与提出者\n"
            f"2. 另一条\n   https://example.com/b\n   另一个片段"
        )

    def do_fetch(url: str, via: str = "") -> str:
        if fetch_log is not None:
            fetch_log.append(url)
        return fetch_reply or f"正文里写着答案 42，来自 {url}"

    registry.register(Tool(
        name="web_search", description="", parameters={
            "type": "object",
            "properties": {"query": {"type": "string"}, "limit": {"type": "integer"}},
            "required": ["query"],
        }, handler=do_search,
    ))
    registry.register(Tool(
        name="web_fetch", description="", parameters={
            "type": "object",
            "properties": {"url": {"type": "string"}, "via": {"type": "string"}},
            "required": ["url"],
        }, handler=do_fetch,
    ))
    return registry


def _plan_json(**overrides):
    import json
    base = {"core": "术语", "english": ["EnglishTerm"], "answer_type": "number",
            "attribute": "数量", "multihop": True, "hops": ["提出者"],
            "site": ["example.org"]}
    base.update(overrides)
    return json.dumps(base, ensure_ascii=False)


def test_pipeline_runs_five_stages_with_forced_english_angle():
    """规划出的英文词 / site 限定 / 多跳第二跳都必须真正变成检索角度。"""
    search_log: list[str] = []
    fetch_log: list[str] = []
    model = ScriptedModel([
        _plan_json(),
        "https://example.com/a\nhttps://example.com/b",
        "42",
    ])
    pipe = ResearchPipeline(model, _tools(search_log, fetch_log), budget_seconds=40)
    answer = pipe.run("某个冷门术语的数量是多少？")

    assert answer == "42"
    assert [s.name for s in pipe.stages] == ["plan", "search", "select", "fetch", "answer"]
    # 中文核心 / 属性追问 / 多跳 / site / 英文 各占一路
    assert "术语" in search_log
    assert any("EnglishTerm" in q for q in search_log), "英文角度没被强制执行"
    assert any("site:" in q for q in search_log)
    assert any("提出者" in q for q in search_log)
    assert set(fetch_log) == {"https://example.com/a", "https://example.com/b"}
    assert len(model.calls) == 3, "流水线不该退化成多轮 function-calling 循环"


def test_plan_failure_falls_back_to_question_terms():
    """规划调用挂了也不能整题作废：用题面关键词继续检索。"""
    search_log: list[str] = []
    model = ScriptedModel([RuntimeError("boom"), "", "42"])
    pipe = ResearchPipeline(model, _tools(search_log), budget_seconds=40)
    answer = pipe.run("珠穆朗玛峰的海拔高度是多少米？")

    assert answer == "42"
    assert pipe.stages[0].ok is False
    assert search_log and all(isinstance(q, str) and q for q in search_log)


def test_select_failure_falls_back_to_regex_urls():
    """选链接阶段没给出 URL 时，用搜索结果里出现的链接兜底。"""
    fetch_log: list[str] = []
    model = ScriptedModel([_plan_json(), "没有链接", "42"])
    pipe = ResearchPipeline(model, _tools(fetch_log=fetch_log), budget_seconds=40)
    pipe.run("某个冷门术语的数量是多少？")

    assert "https://example.com/a" in fetch_log


def test_answer_never_gives_up_when_model_fails():
    """作答调用失败时用证据候选兜底，绝不交「未查证 / 无法确认」。"""
    model = ScriptedModel([_plan_json(), "https://example.com/a", RuntimeError("boom")])
    pipe = ResearchPipeline(model, _tools(), budget_seconds=40)
    answer = pipe.run("某个冷门术语的数量是多少？")

    assert answer.strip()
    assert not any(word in answer for word in ("未查证", "无法确认", "请提供"))


def test_evidence_agent_records_search_evidence_in_stages():
    """新核心把每个角度的命中写进 stage，dump 能直接看到证据是否进作答。"""
    model = ScriptedModel([
        _plan_json(core="术语", english=[], hops=[], site=[]),
        "https://example.com/a",
        "42",
    ])
    agent = EvidenceAgent(model, _tools(), budget_seconds=40)
    answer = agent.run("某个冷门术语的数量是多少？")

    assert answer == "42"
    search = next(stage for stage in agent.stages if stage["name"] == "search")
    fetch = next(stage for stage in agent.stages if stage["name"] == "fetch")
    assert "角度=" in search["detail"]
    assert "1/1 页成功" in fetch["detail"]


def test_fails_all_model_calls_still_forces_one_gateway_call():
    """整题模型调用全失败时，必须补一次成功调用并采用它的答案。

    否则平台侧「没有登记到任何 token」，而且交出去的只是题面关键词。
    """
    model = ScriptedModel([RuntimeError("plan"), RuntimeError("select"),
                           RuntimeError("answer"), "兜底真答案"])
    pipe = ResearchPipeline(model, _tools(), budget_seconds=40)
    answer = pipe.run("某个冷门术语的数量是多少？")

    assert answer == "兜底真答案"
    assert pipe.model_success == 1
    assert len(model.calls) == 4, "全失败后应恰好补一次保底调用"


def test_parallel_timeout_does_not_wait_for_stragglers():
    """某一路卡住时，并发阶段必须在预算内返回（预检 60s 窗口的硬要求）。"""
    pipe = ResearchPipeline(ScriptedModel([]), _tools(), budget_seconds=40)
    started = time.monotonic()

    def one(item):
        if item == "慢":
            time.sleep(5)
        return item, f"结果-{item}"

    out = pipe._parallel(one, ["快", "慢"], "search", timeout=1.0)
    elapsed = time.monotonic() - started

    assert elapsed < 2.5, "with ThreadPoolExecutor 会 wait=True 把卡住线程等回来"
    assert any(label == "快" for label, _ in out)


def test_queries_are_deduplicated_and_bounded():
    pipe = ResearchPipeline(ScriptedModel([]), _tools(), budget_seconds=40)
    qs = pipe._queries("题面", {"core": "术语", "english": ["A", "B", "C", "D", "E"],
                               "answer_type": "number", "attribute": "数量",
                               "hops": ["提出者"], "site": ["x.org"], "multihop": True})
    assert len(qs) == len(set(qs))
    assert len(qs) <= 7

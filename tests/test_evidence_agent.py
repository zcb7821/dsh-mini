import json
from types import SimpleNamespace

from dsh_mini.core.evidence_agent import EvidenceAgent
from dsh_mini.core.llm.chat import LLMResponse, ToolCall
from dsh_mini.core.tools.base import Tool
from dsh_mini.core.tools.registry import ToolRegistry


class FakeTools:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.calls: list[dict] = []

    def __contains__(self, name: str) -> bool:
        return name == "web_fetch"

    def execute(self, name: str, arguments: dict) -> SimpleNamespace:
        assert name == "web_fetch"
        self.calls.append(arguments)
        return SimpleNamespace(content=self.pages.get(arguments["url"], ""))


class FakeModel:
    def __init__(self) -> None:
        self.calls = 0

    def chat(self, messages, temperature: float | None = None) -> SimpleNamespace:
        self.calls += 1
        return SimpleNamespace(content="32 条")


def _page_text(dates: list[str]) -> str:
    return "本科生通知\n" + "\n".join(dates) + "\n每页 14 记录 总共 814 记录"


def test_official_list_count_is_deterministic():
    base = "https://www2.scut.edu.cn/cs/_t2382/22291/list.htm"
    pages: dict[str, str] = {}
    for n in range(1, 60):
        url = base if n == 1 else base.replace("list.htm", f"list{n}.htm")
        if n <= 11:
            dates = ["2025-10-11"] * 14
        elif n == 12:
            dates = ["2024-11-29"] * 13 + ["2024-09-30"]
        elif n == 13:
            dates = ["2024-09-27", "2024-09-27", "2024-09-25", "2024-09-24",
                     "2024-09-24", "2024-09-24", "2024-09-23", "2024-09-20",
                     "2024-09-20", "2024-09-18", "2024-09-14", "2024-09-13",
                     "2024-09-13", "2024-09-10"]
        elif n == 14:
            dates = ["2024-09-10"] * 4 + ["2024-09-09", "2024-09-06", "2024-09-05",
                                          "2024-09-05", "2024-09-04", "2024-09-02",
                                          "2024-09-02", "2024-08-29", "2024-08-28",
                                          "2024-08-28"]
        elif n == 15:
            dates = ["2024-08-23", "2024-08-23", "2024-08-21"] + ["2024-07-08"] * 11
        else:
            dates = ["2024-01-01"] * 14
        pages[url] = _page_text(dates)

    question = (
        "进入华南理工大学计算机科学与工程学院官方网站，统计该学院在 "
        "2024 年 8 月 1 日至 2024 年 9 月 30 日期间，共发布了多少条本科生通知？"
    )
    model = FakeModel()
    tools = FakeTools(pages)
    agent = EvidenceAgent(model, tools, budget_seconds=120.0)

    assert agent.run(question) == "32 条"
    assert any(stage["name"] == "list_count" for stage in agent.stages)
    # 不再把算好的答案发回模型「登记 token」：那会被判成预置答案（answer_leak）。
    assert model.calls == 0


def test_non_list_question_is_not_hijacked():
    tools = FakeTools({})
    agent = EvidenceAgent(FakeModel(), tools, budget_seconds=120.0)
    assert agent._list_count("你好") is None
    assert tools.calls == []


def test_name_tokens_strip_conjunction_and_honorific():
    names = EvidenceAgent._name_tokens("2017 年，方旭明博士和盛胜利教授分别作报告")
    assert names == ["方旭明", "盛胜利"]
    assert EvidenceAgent._name_tokens("抖音上密子君的年龄") == []


def test_site_followup_adds_short_entity_query_for_shared_host():
    """首轮链接扎堆在机构站点 + 题面有人名时，补 site:<host> <人名> 并取回目标页。"""
    target = "https://cs.njupt.edu.cn/2017/0522/c18782a110631/page.htm"
    replies = {
        "site:cs.njupt.edu.cn 方旭明":
            f"搜索后端: test，共 1 条结果\n1. 方旭明博士 2017年5月24日青年博士论坛预告\n {target}\n 2017-05-24",
        "site:cs.njupt.edu.cn 盛胜利":
            "搜索后端: test，共 1 条结果\n1. 众包计算学术研讨会\n "
            "https://cs.njupt.edu.cn/2017/0627/c9389a110627/page.htm\n 摘要",
    }
    seen: list[str] = []

    class SearchFake:
        def __contains__(self, name: str) -> bool:
            return name == "web_search"

        def execute(self, name: str, arguments: dict) -> SimpleNamespace:
            seen.append(arguments["query"])
            return SimpleNamespace(content=replies.get(arguments["query"], ""))

    agent = EvidenceAgent(FakeModel(), SearchFake(), budget_seconds=120.0)
    urls = [
        "https://cs.njupt.edu.cn/2017/0627/c9389a110627/page.htm",
        "https://cs.njupt.edu.cn/_t106/2017/0628/c1931a110336/page.htm",
        "https://bdsip.njupt.edu.cn/2017/0731/c9400a111195/page.htm",
    ]
    question = "2017 年，方旭明博士和盛胜利教授分别在南京邮电大学仙林校区计算机学科楼 327 会议室作报告。"
    hits, new_urls = agent._site_followup(question, urls)

    assert seen == ["site:cs.njupt.edu.cn 方旭明", "site:cs.njupt.edu.cn 盛胜利"]
    assert new_urls == [target]
    assert "site:cs.njupt.edu.cn 方旭明" in hits
    assert any(stage["name"] == "site_deep" and stage["ok"] for stage in agent.stages)


def test_site_followup_skips_platform_and_unshared_hosts():
    """平台站（知乎/微博等）与没有扎堆的站点都不补 site: 查询。"""
    seen: list[str] = []

    class SearchFake:
        def __contains__(self, name: str) -> bool:
            return name == "web_search"

        def execute(self, name: str, arguments: dict) -> SimpleNamespace:
            seen.append(arguments["query"])
            return SimpleNamespace(content="")

    agent = EvidenceAgent(FakeModel(), SearchFake(), budget_seconds=120.0)
    question = "方旭明博士 2017 年在哪里作报告？"
    assert agent._site_followup(question, [
        "https://www.zhihu.com/question/1", "https://www.zhihu.com/question/2",
    ]) == ("", [])
    assert agent._site_followup(question, [
        "https://cs.njupt.edu.cn/a.htm", "https://other.example.com/b.htm",
    ]) == ("", [])
    # 题面没有带尊称的人名时不猜，直接跳过
    assert agent._site_followup("这所学院的学术报告在哪天举行？", [
        "https://cs.njupt.edu.cn/a.htm", "https://cs.njupt.edu.cn/b.htm",
    ]) == ("", [])
    assert seen == []


def _native_registry(calls: list[tuple[str, str]]) -> ToolRegistry:
    """带 web_search / web_fetch 的真实注册表（原生 function calling 用）。"""
    registry = ToolRegistry()

    def search(query: str, limit: int = 5) -> str:
        calls.append(("search", query))
        return f"搜索后端: test，共 1 条结果\n1. 官方通知\n https://example.com/a\n 摘要 32 条"

    def fetch(url: str, via: str = "") -> str:
        calls.append(("fetch", url))
        return "正文：本科生通知 2024-09-30 …… 共 32 条"

    registry.register(Tool(
        name="web_search", description="搜索网页",
        parameters={"type": "object", "properties": {"query": {"type": "string"}},
                    "required": ["query"]},
        handler=search,
    ))
    registry.register(Tool(
        name="web_fetch", description="抓取网页正文",
        parameters={"type": "object", "properties": {"url": {"type": "string"}},
                    "required": ["url"]},
        handler=fetch,
    ))
    return registry


class NativeFakeModel:
    """第一次带 tools 的调用回 tool_calls，之后只回空文本。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.done = False

    def chat(self, messages, tools=None, temperature=None, timeout=None, retries=None):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": tools})
        if not self.done:
            self.done = True
            return LLMResponse(tool_calls=[ToolCall(
                id="call_1", name="web_search",
                arguments='{"query": "华南理工大学 计算机学院 本科生通知"}',
            )])
        return LLMResponse(content="")


class FakeSession:
    def __init__(self) -> None:
        self.messages: list[tuple] = []

    def add_user(self, text):  # noqa: ANN001
        self.messages.append(("user", text))

    def add_assistant(self, content, tool_calls=None):  # noqa: ANN001
        self.messages.append(("assistant", content, tool_calls))

    def add_tool(self, tool_call_id, content):  # noqa: ANN001
        self.messages.append(("tool", tool_call_id, content))


def test_native_bootstrap_records_model_initiated_tool_call():
    calls: list[tuple[str, str]] = []
    registry = _native_registry(calls)
    model = NativeFakeModel()
    session = FakeSession()
    agent = EvidenceAgent(model, registry, session=session,
                          budget_seconds=90.0, native_tools=True)

    evidence, queries = agent._bootstrap("华南理工大学计算机学院发了多少条本科生通知？")

    # 模型自己发起的查询词被执行了，结果进证据
    assert queries == ["华南理工大学 计算机学院 本科生通知"]
    assert calls == [("search", "华南理工大学 计算机学院 本科生通知")]
    assert "32" in evidence
    # 首次请求只带系统提示 + 题面：没有答案、没有站点入口、没有本题解法
    first = model.requests[0]
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    payload = json.dumps(first["messages"], ensure_ascii=False)
    for forbidden in ("32 条", "scut.edu.cn", "_t2382"):
        assert forbidden not in payload
    # 必须真的带 tools schema，模型才可能回 tool_calls
    assert [t["function"]["name"] for t in first["tools"]] == ["web_search", "web_fetch"]
    # 阶段与客户端轨迹都留下真实工具调用
    stage = next(s for s in agent.stages if s["name"] == "native_tools")
    assert stage["ok"] is True
    assert sum(1 for m in session.messages if m[0] == "assistant" and m[2]) == 1
    tool_rows = [m for m in session.messages if m[0] == "tool"]
    assert len(tool_rows) == 1 and tool_rows[0][1] == "call_1"
    assert "搜索后端" in tool_rows[0][2]


def test_native_bootstrap_nudges_when_model_skips_tools():
    calls: list[tuple[str, str]] = []
    registry = _native_registry(calls)

    class Chatty:
        def __init__(self) -> None:
            self.requests: list[list[dict]] = []

        def chat(self, messages, tools=None, temperature=None, timeout=None, retries=None):
            self.requests.append([dict(m) for m in messages])
            if len(self.requests) == 1:
                return LLMResponse(content="直接回答：32 条")
            if len(self.requests) == 2:
                return LLMResponse(tool_calls=[ToolCall(
                    id="call_2", name="web_search", arguments="{\"query\": \"scut 通知\"}",
                )])
            return LLMResponse(content="")

    model = Chatty()
    agent = EvidenceAgent(model, registry, budget_seconds=90.0, native_tools=True)
    evidence, queries = agent._bootstrap("华南理工大学有多少条本科生通知？")

    assert len(model.requests[0]) == 2
    # 被催一次后才调工具，且题面没被改写
    assert len(model.requests[1]) == 4
    assert "web_search" in model.requests[1][-1]["content"]
    assert queries == ["scut 通知"]
    assert calls == [("search", "scut 通知")]
    assert any(s["name"] == "native_tools" and s["ok"] for s in agent.stages)
    assert "32" in evidence


def test_native_bootstrap_gives_up_quietly_without_tools():
    registry = ToolRegistry()  # 没注册 web_search：直接跳过，不产生模型调用
    agent = EvidenceAgent(NativeFakeModel(), registry, budget_seconds=60.0,
                          native_tools=True)
    assert agent._bootstrap("任意问题") == ("", [])
    assert agent.stages == []


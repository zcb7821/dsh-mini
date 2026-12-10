"""agent 主循环与 session 的单元测试（全部使用脚本化假模型，无网络）。"""

from __future__ import annotations

import threading

from dsh_mini.core.agent import Agent
from dsh_mini.core.llm import LLMError, LLMResponse, ToolCall
from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG
from dsh_mini.core.session import Session


class ScriptedModel:
    """按脚本依次返回预设响应，并记录每次请求。"""

    name = "scripted"

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def chat(self, messages, tools=None):
        self.requests.append({"messages": [dict(m) for m in messages], "tools": list(tools or [])})
        if not self.responses:
            return LLMResponse(content="（脚本已用尽）")
        return self.responses.pop(0)


class BrokenModel:
    name = "broken"

    def chat(self, messages, tools=None):
        raise LLMError("401 invalid api key")


def build_agent(model, max_steps: int = 4, max_tool_chars: int = 6000) -> Agent:
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load("session")
    runtime.load("builtin_tools")
    return Agent(
        model=model,
        session=runtime.services["session"],
        tools=runtime.tools,
        max_steps=max_steps,
        max_tool_chars=max_tool_chars,
    )


def test_agent_executes_tool_then_answers():
    model = ScriptedModel(
        [
            LLMResponse(content="我调用一下 echo", tool_calls=[ToolCall(id="c1", name="echo", arguments='{"text": "hi"}')]),
            LLMResponse(content="最终回答：已回显 hi"),
        ]
    )
    agent = build_agent(model)
    events = []
    agent.on_event = events.append

    answer = agent.run("请回显 hi")

    assert answer == "最终回答：已回显 hi"
    assert [e.kind for e in events if e.kind != "request"] == [
        "user",
        "assistant",
        "tool_call",
        "tool_result",
        "final",
    ]

    tool_messages = [message for message in agent.session.raw() if message.role == "tool"]
    assert len(tool_messages) == 1
    assert tool_messages[0].content == "echo: hi"
    assert tool_messages[0].tool_call_id == "c1"

    # 工具 schema 已传给模型，且第二轮带上了 tool 结果
    assert model.requests[0]["tools"][0]["type"] == "function"
    assert model.requests[1]["messages"][-1]["role"] == "tool"


def test_agent_runs_parallel_tool_calls_concurrently():
    """同一轮里的多个调用要并发执行：串行会把时间预算全烧在等网络上。

    用 Barrier(2) 证明并发 —— 串行执行时第一个调用永远等不到第二个，只能超时抛错。
    """
    barrier = threading.Barrier(2, timeout=5)
    model = ScriptedModel(
        [
            LLMResponse(
                content="我同时查两件事",
                tool_calls=[
                    ToolCall(id="c1", name="echo", arguments='{"text": "a"}'),
                    ToolCall(id="c2", name="echo", arguments='{"text": "b"}'),
                ],
            ),
            LLMResponse(content="两件事都查完了"),
        ]
    )
    agent = build_agent(model)
    original = agent.tools.execute

    def rendezvous(name, arguments):
        barrier.wait()  # 串行时这里会超时 → BrokenBarrierError
        return original(name, arguments)

    agent.tools.execute = rendezvous

    answer = agent.run("并发查两件事")

    assert answer == "两件事都查完了"
    tool_messages = [message for message in agent.session.raw() if message.role == "tool"]
    assert [message.tool_call_id for message in tool_messages] == ["c1", "c2"]  # 顺序仍按模型给的
    assert [message.content for message in tool_messages] == ["echo: a", "echo: b"]


def test_agent_returns_direct_answer_without_tools():
    model = ScriptedModel([LLMResponse(content="你好，我是 dsh-mini")])
    agent = build_agent(model)

    assert agent.run("你好") == "你好，我是 dsh-mini"
    assert len(model.requests) == 1


def test_agent_stops_at_max_steps_and_forces_an_answer():
    """步数用尽不能再返回「请补充信息」——要带着已有结果收尾作答。"""
    looping = LLMResponse(tool_calls=[ToolCall(id="c", name="now", arguments="{}")])
    model = ScriptedModel([looping, looping, LLMResponse(content="最终答案：已知部分")])
    agent = build_agent(model, max_steps=2)

    answer = agent.run("一直调工具")

    assert answer == "最终答案：已知部分"
    assert len(model.requests) == 3
    # 收尾那次请求不带 tools，模型只能输出答案
    assert model.requests[-1]["tools"] == []
    assert "工具预算已经用完" in model.requests[-1]["messages"][-1]["content"]


def test_agent_stops_when_time_budget_runs_out():
    """时间预算到了也一样收尾（评测单题 180 秒硬超时，超时就是 0 分）。"""
    looping = LLMResponse(tool_calls=[ToolCall(id="c", name="now", arguments="{}")])
    model = ScriptedModel([LLMResponse(content="时间到了也能答")])
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load("session")
    runtime.load("builtin_tools")
    agent = Agent(
        model=model,
        session=runtime.services["session"],
        tools=runtime.tools,
        max_steps=5,
        budget_seconds=0.0,
    )

    answer = agent.run("随便问")

    assert answer == "时间到了也能答"
    assert len(model.requests) == 1
    assert model.requests[0]["tools"] == []



def test_agent_reports_unknown_tool_to_model():
    model = ScriptedModel(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="nope", arguments="{}")]),
            LLMResponse(content="工具不存在，我换个方式回答"),
        ]
    )
    agent = build_agent(model)

    agent.run("调用不存在的工具")

    tool_message = [m for m in agent.session.raw() if m.role == "tool"][0]
    assert "未知工具" in tool_message.content


def test_agent_truncates_long_tool_output():
    long_text = "x" * 500
    model = ScriptedModel(
        [
            LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments='{"text": "%s"}' % long_text)]),
            LLMResponse(content="好"),
        ]
    )
    agent = build_agent(model, max_tool_chars=50)

    agent.run("回显长文本")

    tool_message = [m for m in agent.session.raw() if m.role == "tool"][0]
    assert "已截断" in tool_message.content
    assert len(tool_message.content) < 500


def test_agent_surfaces_llm_error_as_answer():
    agent = build_agent(BrokenModel())

    answer = agent.run("你好")

    assert "模型调用失败" in answer
    assert "401" in answer


def test_session_messages_include_system_prompt_and_tool_fields():
    session = Session(system_prompt="sys")
    session.add_user("q")
    session.add_assistant("", [{"id": "c1", "type": "function", "function": {"name": "echo", "arguments": "{}"}}])
    session.add_tool("c1", "r")

    messages = session.messages

    assert messages[0] == {"role": "system", "content": "sys"}
    assert messages[2]["tool_calls"][0]["id"] == "c1"
    assert messages[3] == {"role": "tool", "content": "r", "tool_call_id": "c1"}


def test_session_trim_never_leaves_orphan_tool_message():
    session = Session(max_messages=2)
    session.add_user("q1")
    session.add_assistant("", [{"id": "c1", "type": "function", "function": {"name": "echo", "arguments": "{}"}}])
    session.add_tool("c1", "r")
    session.add_user("q2")

    session.trim()

    roles = [message.role for message in session.raw()]
    assert len(roles) <= 2
    assert roles and roles[0] != "tool"


def test_session_clear_keeps_system_prompt():
    session = Session(system_prompt="sys")
    session.add_user("q")
    session.clear()

    assert len(session) == 0
    assert session.messages == [{"role": "system", "content": "sys"}]

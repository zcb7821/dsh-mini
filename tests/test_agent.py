"""agent 主循环与 session 的单元测试（全部使用脚本化假模型，无网络）。"""

from __future__ import annotations

import json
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
    assert any(m["role"] == "tool" for m in model.requests[1]["messages"])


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


def test_evidence_ledger_accumulates_candidates_from_tool_results():
    """工具结果里的候选数字 / 专名要累积到账本，且去重。"""
    echo = lambda n, text: LLMResponse(
        tool_calls=[ToolCall(id=n, name="echo", arguments=f'{{"text": "{text}"}}')]
    )
    model = ScriptedModel(
        [
            echo("c1", "上市开支 5,733 千美元"),
            echo("c2", "上市开支 5,733 千美元 另一条 332 个回答"),
            LLMResponse(content="答完了"),
        ]
    )
    agent = build_agent(model)
    agent.run("查数字")

    ledger = agent.evidence_ledger
    assert any("5,733" in piece for piece in ledger), ledger
    assert any("332" in piece for piece in ledger), ledger
    # 同一候选只留一份（排除「上市开支」这种非数字片段也无所谓，关键是不重复整串）
    assert len(ledger) == len(set(ledger))


def test_ledger_injected_once_at_tail_even_across_rounds():
    """每一轮都把账本注入末尾，但上下文里始终只有一份，避免重复浪费 token。"""
    echo = lambda n, text: LLMResponse(
        tool_calls=[ToolCall(id=n, name="echo", arguments=f'{{"text": "{text}"}}')]
    )
    model = ScriptedModel(
        [
            echo("c1", "答案 12,345 元"),
            echo("c2", "另一个数字 6,789 元"),
            echo("c3", "第三个 111 元"),
            LLMResponse(content="最终"),
        ]
    )
    agent = build_agent(model, max_steps=4)
    agent.run("多轮查数字")

    # 最后一轮请求末尾就是账本消息，且整段上下文里只有一条账本
    msgs = model.requests[-1]["messages"]
    assert msgs[-1]["role"] == "user"
    assert "证据账本" in msgs[-1]["content"]
    ledger_blocks = [m for m in msgs if "证据账本" in str(m.get("content", ""))]
    assert len(ledger_blocks) == 1, [m["content"][:40] for m in ledger_blocks]


def test_final_answer_round_includes_ledger():
    """步数用尽的强制收尾也要带上账本，避免收尾时看不到搜到的候选。"""
    looping = LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments='{"text": "关键数字 9,999 美元"}')])
    model = ScriptedModel([looping, LLMResponse(content="收尾答案")])
    agent = build_agent(model, max_steps=1)
    agent.run("查关键数字")

    final_msgs = model.requests[-1]["messages"]
    assert model.requests[-1]["tools"] == []
    assert any("证据账本" in str(m.get("content", "")) for m in final_msgs)


def test_pick_best_answer_prefers_ledger_coverage_over_evasive():
    """收尾共识：选覆盖账本候选最多的答案，同覆盖时排除「未查证」逃避答案。"""
    from dsh_mini.core.agent_loop.loop import _pick_best_answer

    ledger = ["5,733", "332 个回答", "UIUC"]
    evasive = "相关数字未查证，无法确认具体来源。"
    concrete = "上市开支为 5,733 千美元；另一答主有 332 个回答。"
    # concrete 覆盖 2 个候选且非逃避；evasive 覆盖 0 个
    assert _pick_best_answer([evasive, concrete], ledger) == concrete


def test_pick_best_answer_single_and_empty():
    from dsh_mini.core.agent_loop.loop import _pick_best_answer

    assert _pick_best_answer([], ["x"]) == ""
    assert _pick_best_answer(["   "], ["x"]) == ""
    assert _pick_best_answer(["唯一答案"], ["x"]) == "唯一答案"


def test_parallel_final_makes_two_calls_and_picks_best():
    """开并行采样后收尾调用两次，选覆盖账本候选多的那份。"""
    import time

    def slow_chat(messages, tools=None, temperature=0.3):
        # 用耗时验证确实并发（串行会是 ~0.4s，并发 ~0.2s）
        time.sleep(0.2)
        from dsh_mini.core.llm import LLMResponse
        if temperature <= 0.1:
            return LLMResponse(content="未查证，没有可靠来源。")
        return LLMResponse(content="毕业院校是 UIUC。")

    agent = build_agent(ScriptedModel([LLMResponse(tool_calls=[ToolCall(id="c1", name="echo", arguments='{"text":"UIUC 学历"}')])]))
    agent.parallel_final = True
    agent.model = type("M", (), {"name": "scripted", "chat": staticmethod(slow_chat)})()
    agent.evidence_ledger.append("UIUC")
    t = time.monotonic()
    answer = agent.run("查学历")
    elapsed = time.monotonic() - t
    assert "UIUC" in answer
    assert elapsed < 0.5, f"收尾应并发两次，实测 {elapsed:.2f}s"




# ------------------------------------------------------- 零工具放弃守卫
def test_zero_tool_giveup_is_nudged_back_to_tools():
    """题面点名要用工具，模型却一次没调就说「没收到」→ 拦一次，拉回工具循环。"""
    model = ScriptedModel([
        LLMResponse(content="没有收到图片，请重新上传后再问我。"),
        LLMResponse(content="查到了，编号是 1113。"),
    ])
    agent = build_agent(model, max_steps=6)
    agent.retry_giveup = True

    answer = agent.run("请调用网页搜索工具找到 RFC 文档，再用网页抓取工具打开原文查出日期。")

    assert answer == "查到了，编号是 1113。"
    assert len(model.requests) == 2, "第一次放弃应被拦，重新请求一次"
    # 第二次请求里应带上「立刻调用工具」的提醒
    second_text = " ".join(str(m.get("content", "")) for m in model.requests[1]["messages"])
    assert "还没有调用任何工具" in second_text


def test_giveup_guard_off_by_default():
    """开关关着时（交互 TUI / 单测）行为不变：放弃就如实返回。"""
    model = ScriptedModel([LLMResponse(content="没有收到图片，请重新上传。")])
    agent = build_agent(model)

    answer = agent.run("请调用网页搜索工具查一下。")

    assert "没有收到图片" in answer
    assert len(model.requests) == 1


def test_giveup_after_tool_use_is_not_blocked():
    """已经调过真检索工具再给结论（哪怕含「未查证」）不该被守卫误拦。"""
    from dsh_mini.core.tools import Tool

    model = ScriptedModel([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="web_search", arguments='{"query":"年份"}')]),
        LLMResponse(content="查过了，这部分未查证，其余是 2024 年。"),
    ])
    agent = build_agent(model, max_steps=6)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=lambda query: f"结果：{query}",
    ))
    agent.retry_giveup = True

    answer = agent.run("请调用网页搜索工具查出年份。")

    assert "未查证" in answer
    assert len(model.requests) == 2, "真检索工具调用过就不该再触发守卫"


# ------------------------------------------------------- 检索去重（省时间）
def test_duplicate_searches_are_skipped_in_one_turn():
    """一轮里连发多条相似查询时，只真正执行互不重合的角度，其余回灌跳过提示。"""
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []

    def fake_search(query: str) -> str:
        calls_seen.append(query)
        return f"结果：{query}"

    model = ScriptedModel([
        LLMResponse(tool_calls=[
            ToolCall(id="c1", name="web_search", arguments='{"query":"赵泠 知乎 回答数"}'),
            ToolCall(id="c2", name="web_search", arguments='{"query":"赵泠 知乎 回答了几个问题"}'),
            ToolCall(id="c3", name="web_search", arguments='{"query":"MiniMax 上市开支 美元"}'),
        ]),
        LLMResponse(content="基于两条结果作答"),
    ])
    agent = build_agent(model)
    agent.tools.register(Tool(
        name="web_search",
        description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=fake_search,
    ))
    agent.dedupe_searches = True

    agent.run("查两个问题")

    # c2 与 c1 高相似被跳过，只有 c1/c3 真执行
    assert calls_seen == ["赵泠 知乎 回答数", "MiniMax 上市开支 美元"]
    # 跳过的调用也在轨迹/会话里留下了对应 tool 消息（session 完整）
    second = model.requests[1]["messages"]
    tool_msgs = [m for m in second if m.get("role") == "tool"]
    assert len(tool_msgs) == 3, "三条 tool_call 都要有回灌，不能让 session 缺消息"
    assert any("已合并跳过" in (m.get("content") or "") for m in tool_msgs)


def test_dedupe_off_by_default_executes_all():
    """开关关着时（交互 TUI / 单测）行为不变：所有查询都执行。"""
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []
    model = ScriptedModel([
        LLMResponse(tool_calls=[
            ToolCall(id="c1", name="web_search", arguments='{"query":"赵泠 知乎 回答数"}'),
            ToolCall(id="c2", name="web_search", arguments='{"query":"赵泠 知乎 回答了几个问题"}'),
        ]),
        LLMResponse(content="答"),
    ])
    agent = build_agent(model)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=lambda query: (calls_seen.append(query), f"结果：{query}")[1],
    ))
    agent.run("查")
    assert len(calls_seen) == 2


def test_duplicate_searches_skipped_across_turns():
    """同一问题拆成多轮、每轮换说法搜索时，跨轮去重仍拦住重复查询。"""
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []

    def fake_search(query: str) -> str:
        calls_seen.append(query)
        return f"结果：{query}"

    # 三轮，每轮一条查询；后两条与第一条高度相似
    model = ScriptedModel([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="web_search", arguments='{"query":"赵泠 知乎 回答数"}')]),
        LLMResponse(tool_calls=[ToolCall(id="c2", name="web_search", arguments='{"query":"赵泠 知乎 回答数量统计"}')]),
        LLMResponse(tool_calls=[ToolCall(id="c3", name="web_search", arguments='{"query":"赵泠 知乎 回答了几个问题"}')]),
        LLMResponse(content="最终答案"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=fake_search,
    ))
    agent.dedupe_searches = True

    agent.run("查")

    # 后两条换汤不换药，跨轮被拦；只有第一条真执行
    assert calls_seen == ["赵泠 知乎 回答数"]
    assert len(agent.seen_queries) == 1


def test_seen_queries_reset_per_question():
    """不同题目之间去重状态要清空，不能把上一题的查询当成这一题的重复。"""
    from dsh_mini.core.tools import Tool

    model = ScriptedModel([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="web_search", arguments='{"query":"北京中轴线 编号"}')]),
        LLMResponse(content="答1"),
        LLMResponse(tool_calls=[ToolCall(id="c2", name="web_search", arguments='{"query":"北京中轴线 编号"}')]),
        LLMResponse(content="答2"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=lambda query: f"结果：{query}",
    ))
    agent.dedupe_searches = True

    agent.run("第一题")
    assert len(agent.seen_queries) == 1
    agent.run("第二题")
    # 第二题开始时清空，同一个查询应能重新执行，历史仍只有本题的一条
    assert len(agent.seen_queries) == 1


def test_hard_search_budget_caps_total_searches():
    """即使查询各不相同，每题真实搜索次数也不超过硬上限（兜底相似度漏判）。"""
    from dsh_mini.core.text.query_text import dedupe_queries as _  # noqa: F401
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []

    # 一轮发 12 条互不相似的查询，硬上限应把真实执行压到 8
    topics = [
        "北京中轴线 世界遗产 编号", "MiniMax 上市开支 美元", "图灵奖 2022 得主",
        "国际单位制 词头 10的负27", "世界杯 冠军 2022", "RFC 9114 HTTP3 日期",
        "诺奖 物理 2024 得主", "知乎 回答数 排行", "GPT-5 发布时间",
        "量子计算 突破 2025", "奥斯卡 最佳影片 2024", "奥运 金牌榜 2024",
    ]
    tool_calls = [
        ToolCall(id=f"c{i}", name="web_search", arguments=json.dumps({"query": q}))
        for i, q in enumerate(topics)
    ]
    model = ScriptedModel([
        LLMResponse(tool_calls=tool_calls),
        LLMResponse(content="答"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=lambda query: (calls_seen.append(query), f"结果：{query}")[1],
    ))
    agent.dedupe_searches = True

    agent.run("查")
    # 单轮上限 8 先于每题硬上限 10 生效
    assert len(calls_seen) == 8, f"单轮上限应限制为 8，实际执行 {len(calls_seen)}"
    assert agent.search_runs == 8


def test_hard_search_budget_caps_across_turns():
    """两轮各发不同查询，累计真实搜索不超过每题硬上限 8。"""
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []
    topics = [
        "北京中轴线 世界遗产 编号", "MiniMax 上市开支 美元", "图灵奖 2022 得主",
        "国际单位制 词头 10的负27", "世界杯 冠军 2022", "RFC 9114 HTTP3 日期",
        "诺奖 物理 2024 得主", "知乎 回答数 排行", "GPT-5 发布时间",
        "量子计算 突破 2025", "奥斯卡 最佳影片 2024", "奥运 金牌榜 2024",
    ]
    # 分两轮，每轮 6 条不同查询（躲过单轮上限 8）
    r1 = LLMResponse(tool_calls=[
        ToolCall(id=f"a{i}", name="web_search", arguments=json.dumps({"query": q}))
        for i, q in enumerate(topics[:6])
    ])
    r2 = LLMResponse(tool_calls=[
        ToolCall(id=f"b{i}", name="web_search", arguments=json.dumps({"query": q}))
        for i, q in enumerate(topics[6:])
    ])
    model = ScriptedModel([r1, r2, LLMResponse(content="答")])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=lambda query: (calls_seen.append(query), f"结果：{query}")[1],
    ))
    agent.dedupe_searches = True

    agent.run("查")
    # 第一轮 6 条，第二轮再执行 4 条后预算耗尽（硬上限 10）
    assert len(calls_seen) == 10, f"跨轮累计应限制为 10，实际执行 {len(calls_seen)}"


def test_local_tool_does_not_satisfy_giveup_guard():
    """只调 echo/now 这类本地工具后甩「没收到」仍要被守卫拦回检索。"""
    model = ScriptedModel([
        LLMResponse(tool_calls=[ToolCall(id="e1", name="echo", arguments='{"text":"hi"}')]),
        LLMResponse(content="没有收到图片，请重新上传。"),
        LLMResponse(content="查到了，RFC-6 的日期是 1969-04-10。"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.retry_giveup = True

    answer = agent.run("请调用网页搜索工具查一下。")
    assert "1969-04-10" in answer
    # echo 不算检索 → 第二次的放弃被拦 → 共 3 次模型请求
    assert len(model.requests) == 3


def test_failed_search_does_not_poison_dedupe_or_budget():
    """失败的检索不能占住去重名额 / 搜索预算，否则模型再也拿不到真正重试。

    回归：probe 里首条查询验证码失败后，后面十几条相似词全被「已合并跳过」，
    模型一次都没真正重试就答「未查证」。修复后失败的查询要退回预算、不进历史。
    """
    from dsh_mini.core.tools import Tool

    calls_seen: list[str] = []

    def fake_search(query: str) -> str:
        calls_seen.append(query)
        if "出处" in query:
            # 模拟 web_search 全后端失败后 Tool.run 的包异常文本
            raise RuntimeError("fan-out 的所有搜索角度都失败了（本机 IP 被验证码封了）")
        return f"结果：{query}"

    # 三轮：第一轮失败，后两轮是相似的换说法 —— 应当真正执行到（而非被跳过）
    model = ScriptedModel([
        LLMResponse(tool_calls=[ToolCall(id="c1", name="web_search", arguments='{"query":"薄肌 梗 出处"}')]),
        LLMResponse(tool_calls=[ToolCall(id="c2", name="web_search", arguments='{"query":"薄肌 梗 提出者"}')]),
        LLMResponse(content="最终答案"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=fake_search,
    ))
    agent.dedupe_searches = True

    agent.run("查")
    # 首条失败后，相似的第二条必须真的执行（不能只靠「已合并跳过」）
    assert calls_seen == ["薄肌 梗 出处", "薄肌 梗 提出者"]
    assert agent.seen_queries == ["薄肌 梗 提出者"], "只有成功的查询才进历史"
    assert agent.search_runs == 1, "失败的查询要退回预算"


def test_failed_search_emits_retry_hint_in_skipped_tool_message():
    """有检索失败时，「已合并跳过」的提示要告诉模型那次没拿到结果、可换角度重试。"""
    from dsh_mini.core.tools import Tool

    def fake_search(query: str) -> str:
        if query.startswith("失败"):
            raise RuntimeError("fan-out 的所有搜索角度都失败了")
        return f"结果：{query}"

    # 同一轮里发 3 条：第一条失败，后两条与它相似被跳过
    model = ScriptedModel([
        LLMResponse(tool_calls=[
            ToolCall(id="c1", name="web_search", arguments='{"query":"失败 关键词 出处"}'),
            ToolCall(id="c2", name="web_search", arguments='{"query":"失败 关键词 梗"}'),
            ToolCall(id="c3", name="web_search", arguments='{"query":"失败 关键词"}'),
        ]),
        LLMResponse(content="答"),
    ])
    agent = build_agent(model, max_steps=8)
    agent.tools.register(Tool(
        name="web_search", description="假搜索",
        parameters={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        handler=fake_search,
    ))
    agent.dedupe_searches = True

    agent.run("查")
    tool_msgs = [m for m in model.requests[1]["messages"] if m.get("role") == "tool"]
    assert any("并未拿到结果" in (m.get("content") or "") for m in tool_msgs)

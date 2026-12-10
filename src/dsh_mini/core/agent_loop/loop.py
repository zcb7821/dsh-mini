"""agent 主循环：模型 ↔ 工具，直到模型给出最终回答。

对照 dsh ``src/core/agent-loop``。这是 core 里最"像 agent"的一段代码，
流程固定为：

1. 把用户消息写进 session；
2. 准备消息（准备流水线）→ 调模型（带上工具 schema）；
3. 模型要调工具 → 执行 → 把结果以 role=tool 回灌 → 回到 2；
4. 模型不再调工具 → 该条 content 就是最终回答。

安全阀：``max_steps`` 限制循环次数（由 AgentScope 守卫），``max_tool_chars``
截断超长工具输出，任何工具异常都只以错误文本回灌，绝不会打断整个会话。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from ..agent.known_event_types import ASSISTANT, ERROR, FINAL, REQUEST, TOOL_CALL, TOOL_RESULT, USER
from ..llm import LLMError
from ..scope import AgentScope, ScopeExceeded
from ..session.ref import SessionRef
from ..session.request_header import RequestHeader

if TYPE_CHECKING:  # 仅类型标注；运行时导入会形成 agent ↔ agent_loop 循环
    from ..agent.agent import Agent

__all__ = ["run_loop"]

#: 预算用尽时的收尾指令：要的是「把已知的答出来」，不是「再解释一遍缺什么」。
FINAL_GUIDANCE = (
    "（本轮的工具预算已经用完，不能再调用任何工具）请立刻基于上面已经拿到的工具结果，"
    "直接给出最终答案：把题目问到的每一项都答出来，并附上你实际参考过的链接；"
    "确实没查到的那一项写「未查证」，其余照常作答。"
    "不要再说明你还要查什么，也不要只给计划。"
)


def run_loop(agent: "Agent", user_text: str) -> str:
    """驱动一轮完整的「提问 → 工具调用 → 回答」。"""
    text = (user_text or "").strip()
    if not text:
        return "请输入内容。"

    session = agent.session
    session.add_user(text)
    scope = AgentScope(session_id=session.id, max_steps=agent.max_steps, on_event=agent.forward_event)
    agent.last_scope = scope
    scope.emit(USER, content=text)

    while True:
        if agent.budget_seconds is not None and scope.elapsed_ms >= agent.budget_seconds * 1000:
            return _final_answer(agent, scope, reason=f"时间预算（{agent.budget_seconds:.0f} 秒）用尽")
        try:
            step = scope.begin_step()
        except ScopeExceeded:
            return _final_answer(agent, scope, reason=f"已达到最大工具调用步数（{agent.max_steps}）")

        messages = session.build_request_messages(agent.tools.names())
        header = RequestHeader(
            session=SessionRef(session.id, session.turn),
            model=getattr(agent.model, "name", "?"),
            turn=step,
            tool_names=tuple(agent.tools.names()),
            message_count=len(messages),
        )
        scope.emit(REQUEST, **header.as_dict())

        try:
            response = agent.model.chat(messages, tools=agent.tools.schemas() or None)
        except LLMError as exc:
            message = f"模型调用失败：{exc}"
            scope.emit(ERROR, content=message, step=step)
            return message

        session.add_assistant(
            response.content,
            [call.to_api() for call in response.tool_calls] or None,
        )
        if response.content and response.tool_calls:
            # 只有"边想边调工具"的中间说明才单独推送；最终回答走 final 事件
            scope.emit(ASSISTANT, content=response.content, step=step)

        if not response.tool_calls:
            session.trim()
            answer = response.content or "（模型返回了空内容）"
            scope.emit(FINAL, content=answer, steps=step, elapsed_ms=scope.elapsed_ms)
            return answer

        calls = list(response.tool_calls)
        if agent.budget_seconds is not None and scope.elapsed_ms >= agent.budget_seconds * 1000:
            # 预算到点了：这批工具一个都不执行，直接收尾（未完成的调用由准备流水线补洞）
            return _final_answer(agent, scope, reason=f"时间预算（{agent.budget_seconds:.0f} 秒）用尽")

        # 先把调用事件按顺序发出去（轨迹里「谁被调用」的顺序 = 模型给顺序），
        # 再执行、再按同样顺序回灌结果：并行执行不会打乱轨迹顺序。
        for call in calls:
            scope.emit(TOOL_CALL, id=call.id, name=call.name, arguments=call.arguments, step=step)

        for call, result in zip(calls, _execute_calls(agent, calls)):
            content = agent.truncate_tool_output(result.content)
            scope.emit(
                TOOL_RESULT,
                id=call.id,
                name=call.name,
                ok=result.ok,
                content=content,
                elapsed_ms=result.elapsed_ms,
                step=step,
            )
            session.add_tool(call.id, content)

        session.trim()


#: 一轮里最多并行几个工具。搜索 / 抓取都是纯 I/O，并发跑一轮能省掉一半以上等待时间
#: —— 评测给的单题时间是硬上限，省下来的时间就是多一次检索的机会。
_MAX_PARALLEL_TOOLS = 4


def _execute_calls(agent: "Agent", calls: list) -> list:
    """执行一轮里的所有工具调用；多个调用且互不依赖时并发跑。"""
    if len(calls) == 1:
        call = calls[0]
        return [agent.tools.execute(call.name, call.arguments)]
    with ThreadPoolExecutor(max_workers=min(len(calls), _MAX_PARALLEL_TOOLS)) as pool:
        futures = [pool.submit(agent.tools.execute, call.name, call.arguments) for call in calls]
        return [future.result() for future in futures]


def _final_answer(agent: "Agent", scope: AgentScope, reason: str) -> str:
    """预算用尽后强制收尾：再问一次模型，但**不给工具**，只要答案。

    以前的做法是直接返回「已达到最大工具调用步数…请补充信息」，等于把已经查到
    的证据全扔了 —— 评测里这题直接 0 分。现在改为：带着已有工具结果再请求一次，
    模型只能输出最终答案。
    """
    session = agent.session
    messages = session.build_request_messages(agent.tools.names())
    messages.append({"role": "user", "content": FINAL_GUIDANCE})
    scope.emit(REQUEST, phase="final", reason=reason, message_count=len(messages))
    try:
        response = agent.model.chat(messages)  # 注意：不传 tools，逼它收尾
    except LLMError as exc:
        message = f"{reason}，且收尾请求失败：{exc}"
        scope.emit(ERROR, content=message)
        return message

    answer = (response.content or "").strip()
    if not answer:
        message = f"{reason}，模型没有给出内容。"
        scope.emit(ERROR, content=message)
        return message

    session.add_assistant(answer)
    session.trim()
    scope.emit(FINAL, content=answer, steps=scope.step, elapsed_ms=scope.elapsed_ms, forced=True, reason=reason)
    return answer

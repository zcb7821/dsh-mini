"""Agent 主循环：模型 ↔ 工具，直到模型给出最终回答。

这是 dsh core 里最"像 agent"的一段代码，流程固定为：

1. 把用户消息写进 session；
2. 准备消息（准备流水线）→ 调模型（带上工具 schema）；
3. 模型要调工具 → 执行 → 把结果以 role=tool 回灌 → 回到 2；
4. 模型不再调工具 → 该条 content 就是最终回答。

安全阀：``max_steps`` 限制循环次数（由 AgentScope 守卫），``max_tool_chars``
截断超长工具输出，任何工具异常都只以错误文本回灌，绝不会打断整个会话。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..tools.registry import ToolRegistry
from .known_event_types import ASSISTANT, ERROR, FINAL, REQUEST, TOOL_CALL, TOOL_RESULT, USER
from .llm import ChatModel, LLMError
from .scope import AgentScope, ScopeExceeded
from .session import Session
from .session.ref import SessionRef
from .session.request_header import RequestHeader

__all__ = ["Agent", "AgentEvent", "MAX_TOOL_OUTPUT_CHARS"]

MAX_TOOL_OUTPUT_CHARS = 6000


@dataclass
class AgentEvent:
    """运行过程中的事件，TUI / 日志可以订阅后做实时展示。"""

    kind: str  # user | assistant | request | tool_call | tool_result | final | error
    data: dict[str, Any] = field(default_factory=dict)


class Agent:
    def __init__(
        self,
        model: ChatModel,
        session: Session,
        tools: ToolRegistry,
        max_steps: int = 6,
        max_tool_chars: int = MAX_TOOL_OUTPUT_CHARS,
        on_event: Callable[[AgentEvent], None] | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 至少为 1")
        self.model = model
        self.session = session
        self.tools = tools
        self.max_steps = max_steps
        self.max_tool_chars = max_tool_chars
        self.on_event = on_event
        self.last_scope: AgentScope | None = None

    # ------------------------------------------------------------------ 主流程
    def run(self, user_text: str) -> str:
        """处理一轮用户输入，返回最终回答文本。"""
        text = (user_text or "").strip()
        if not text:
            return "请输入内容。"

        self.session.add_user(text)
        scope = AgentScope(session_id=self.session.id, max_steps=self.max_steps, on_event=self._forward)
        self.last_scope = scope
        scope.emit(USER, content=text)

        while True:
            try:
                step = scope.begin_step()
            except ScopeExceeded:
                message = (
                    f"已达到最大工具调用步数（{self.max_steps}），为避免死循环已停止。"
                    "请补充信息或调整问题后重试。"
                )
                scope.emit(ERROR, content=message)
                return message

            messages = self.session.build_request_messages(self.tools.names())
            header = RequestHeader(
                session=SessionRef(self.session.id, self.session.turn),
                model=getattr(self.model, "name", "?"),
                turn=step,
                tool_names=tuple(self.tools.names()),
                message_count=len(messages),
            )
            scope.emit(REQUEST, **header.as_dict())

            try:
                response = self.model.chat(messages, tools=self.tools.schemas() or None)
            except LLMError as exc:
                message = f"模型调用失败：{exc}"
                scope.emit(ERROR, content=message, step=step)
                return message

            self.session.add_assistant(
                response.content,
                [call.to_api() for call in response.tool_calls] or None,
            )
            if response.content and response.tool_calls:
                # 只有"边想边调工具"的中间说明才单独推送；最终回答走 final 事件
                scope.emit(ASSISTANT, content=response.content, step=step)

            if not response.tool_calls:
                self.session.trim()
                answer = response.content or "（模型返回了空内容）"
                scope.emit(FINAL, content=answer, steps=step, elapsed_ms=scope.elapsed_ms)
                return answer

            for call in response.tool_calls:
                scope.emit(TOOL_CALL, id=call.id, name=call.name, arguments=call.arguments, step=step)
                result = self.tools.execute(call.name, call.arguments)
                content = self._truncate(result.content)
                scope.emit(
                    TOOL_RESULT,
                    id=call.id,
                    name=call.name,
                    ok=result.ok,
                    content=content,
                    elapsed_ms=result.elapsed_ms,
                    step=step,
                )
                self.session.add_tool(call.id, content)

            self.session.trim()

    # -------------------------------------------------------------------- 工具
    def _truncate(self, content: str) -> str:
        if len(content) <= self.max_tool_chars:
            return content
        return content[: self.max_tool_chars] + f"\n…（已截断，原始长度 {len(content)} 字符）"

    def _forward(self, kind: str, data: dict[str, Any]) -> None:
        """AgentScope 事件 → AgentEvent，交给展示层。"""
        if self.on_event is None:
            return
        self.on_event(AgentEvent(kind=kind, data=dict(data)))

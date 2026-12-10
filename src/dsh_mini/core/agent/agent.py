"""Agent：一次对话的身份与状态（对照 dsh ``src/core/agent``）。

这里只回答「agent 是什么」——它持有模型、会话、工具清单和预算配置；
「怎么一轮轮跑」在 :mod:`dsh_mini.core.agent_loop`。拆开的好处是：

* agent 可以脱离循环单独构造（TUI 只关心它的事件回调）；
* 循环算法可以脱离 TUI 单独测试（脚本化假模型直接驱动）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..llm import ChatModel
from ..scope import AgentScope
from ..session import Session
from ..tools.registry import ToolRegistry

__all__ = ["Agent", "AgentEvent", "MAX_TOOL_OUTPUT_CHARS"]

#: 单条工具输出最多回灌这么多字符，防止把上下文撑爆
MAX_TOOL_OUTPUT_CHARS = 6000


@dataclass
class AgentEvent:
    """运行过程中的事件，TUI / 日志可以订阅后做实时展示。"""

    kind: str  # user | assistant | request | tool_call | tool_result | final | error
    data: dict[str, Any] = field(default_factory=dict)


class Agent:
    """把模型、会话、工具绑在一起；``run()`` 交给 agent_loop 驱动。"""

    def __init__(
        self,
        model: ChatModel,
        session: Session,
        tools: ToolRegistry,
        max_steps: int = 6,
        max_tool_chars: int = MAX_TOOL_OUTPUT_CHARS,
        on_event: Callable[[AgentEvent], None] | None = None,
        budget_seconds: float | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps 至少为 1")
        self.model = model
        self.session = session
        self.tools = tools
        self.max_steps = max_steps
        self.max_tool_chars = max_tool_chars
        self.on_event = on_event
        #: 本轮墙上时钟预算（秒）。评测平台单题有 180 秒硬超时，超时=0 分，
        #: 所以宁可提前收尾答出来。``None`` 表示不限（交互式 TUI 用）。
        self.budget_seconds = budget_seconds
        self.last_scope: AgentScope | None = None

    # ------------------------------------------------------------------ 主流程
    def run(self, user_text: str) -> str:
        """处理一轮用户输入，返回最终回答文本（实现见 agent_loop）。"""
        # 延迟导入：agent 与 agent_loop 互相引用，放在函数里打断导入环
        from ..agent_loop import run_loop

        return run_loop(self, user_text)

    # -------------------------------------------------------------------- 工具
    def truncate_tool_output(self, content: str) -> str:
        """超长工具输出截断后再回灌给模型。"""
        if len(content) <= self.max_tool_chars:
            return content
        return content[: self.max_tool_chars] + f"\n…（已截断，原始长度 {len(content)} 字符）"

    def forward_event(self, kind: str, data: dict[str, Any]) -> None:
        """AgentScope 事件 → AgentEvent，交给展示层。"""
        if self.on_event is None:
            return
        self.on_event(AgentEvent(kind=kind, data=dict(data)))

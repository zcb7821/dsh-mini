"""agent 运行时（对照 dsh ``src/core/agent``）。

- ``agent``              Agent 本体：模型 / 会话 / 工具 / 预算配置
- ``known_event_types``  事件协议常量

主循环不在这个包里，见 :mod:`dsh_mini.core.agent_loop`；
模型适配见 :mod:`dsh_mini.core.llm`；步数预算见 :mod:`dsh_mini.core.scope`。
"""

from .agent import MAX_TOOL_OUTPUT_CHARS, Agent, AgentEvent
from .known_event_types import ASSISTANT, ERROR, FINAL, REQUEST, TOOL_CALL, TOOL_RESULT, USER

__all__ = [
    "ASSISTANT",
    "Agent",
    "AgentEvent",
    "ERROR",
    "FINAL",
    "MAX_TOOL_OUTPUT_CHARS",
    "REQUEST",
    "TOOL_CALL",
    "TOOL_RESULT",
    "USER",
]


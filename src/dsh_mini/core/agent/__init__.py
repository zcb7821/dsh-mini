"""agent 运行时（对照 dsh ``src/core/agent``）。

- ``agent_loop``   Agent 主循环
- ``llm``          ChatModel 协议 / DeepSeek 适配 / 离线演示模型
- ``scope``        一次 run() 的步数预算与事件总线
- ``session``      会话状态、视图、工具配对、准备流水线与分叉
- ``known_event_types``  事件协议常量
"""

from .agent_loop import Agent, AgentEvent
from .llm import ChatModel, DeepSeekModel, LLMError, LLMResponse, OfflineModel, ToolCall
from .scope import AgentScope, ScopeExceeded
from .session import Message, Session, SessionState

__all__ = [
    "Agent",
    "AgentEvent",
    "AgentScope",
    "ChatModel",
    "DeepSeekModel",
    "LLMError",
    "LLMResponse",
    "Message",
    "OfflineModel",
    "ScopeExceeded",
    "Session",
    "SessionState",
    "ToolCall",
]

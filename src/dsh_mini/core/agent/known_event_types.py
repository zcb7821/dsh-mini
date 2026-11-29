"""事件类型常量（对照 dsh ``known-event-types.ts``）。

单独成模块的原因：事件名是 agent 与展示层之间的协议，散落在字符串里迟早写错。
"""

from __future__ import annotations

__all__ = [
    "ALL_EVENT_TYPES",
    "ASSISTANT",
    "ERROR",
    "FINAL",
    "REQUEST",
    "TOOL_CALL",
    "TOOL_RESULT",
    "USER",
]

USER = "user"
ASSISTANT = "assistant"
REQUEST = "request"
TOOL_CALL = "tool_call"
TOOL_RESULT = "tool_result"
FINAL = "final"
ERROR = "error"

ALL_EVENT_TYPES = (USER, ASSISTANT, REQUEST, TOOL_CALL, TOOL_RESULT, FINAL, ERROR)

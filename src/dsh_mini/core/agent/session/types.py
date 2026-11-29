"""会话内部数据结构：Message 与 SessionState。

对照 dsh ``src/core/agent/session/types.ts``：内部状态与 API 视图分离，
Message 自己负责无损导出成 function-calling 需要的 dict。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

__all__ = ["Message", "SessionState", "new_session_id"]


def new_session_id() -> str:
    """短会话 id，便于日志里区分并发的会话。"""
    return f"sess-{uuid4().hex[:8]}"


@dataclass
class Message:
    """一条对话消息，可无损导出为 API 需要的格式。"""

    role: str
    content: str = ""
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None

    def to_api(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.tool_calls:
            payload["tool_calls"] = self.tool_calls
        if self.tool_call_id:
            payload["tool_call_id"] = self.tool_call_id
        return payload


@dataclass
class SessionState:
    """会话的可序列化状态（id + 系统提示词 + 消息列表）。"""

    id: str = field(default_factory=new_session_id)
    system_prompt: str = ""
    max_messages: int = 60
    messages: list[Message] = field(default_factory=list)

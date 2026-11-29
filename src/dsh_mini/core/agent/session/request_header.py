"""请求头：一次模型调用的元信息。

对照 dsh ``session/request-header.ts``。它不参与 prompt，但会被写进事件流，
让 TUI / 日志能回答“这一轮用的什么模型、带了多少工具和历史”。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ref import SessionRef

__all__ = ["RequestHeader"]


@dataclass(frozen=True)
class RequestHeader:
    session: SessionRef
    model: str
    turn: int
    tool_names: tuple[str, ...] = ()
    message_count: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "session": str(self.session),
            "model": self.model,
            "turn": self.turn,
            "tools": len(self.tool_names),
            "tool_names": list(self.tool_names),
            "messages": self.message_count,
        }

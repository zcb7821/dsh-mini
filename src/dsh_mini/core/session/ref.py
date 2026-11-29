"""会话引用：日志 / 事件里用的轻量句柄（id + 轮次）。

对照 dsh ``session/ref.ts``。事件里带上它，就能把一次模型请求定位到
“哪个会话的第几轮”，而不必把整个 Session 对象塞进事件。
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["SessionRef"]


@dataclass(frozen=True)
class SessionRef:
    id: str
    turn: int = 0

    def __str__(self) -> str:
        return f"{self.id}#{self.turn}"

"""默认准备阶段实现。

对照 dsh ``session/prepare.ts``：三个 stage 分别解决三类会让 API 报错的历史：

``close-pending-tools``
    上一个 assistant 要求调工具但没拿到结果（进程被杀 / 用户 Ctrl+C），
    补一条“调用被中断”的 tool 消息，保证序列合法；
``drop-orphan-tools``
    裁剪或 fork 之后可能留下没有 assistant 声明的 tool 消息，直接丢掉；
``trim-history``
    超过 ``max_messages`` 时从头裁剪，且绝不把一次工具调用和它的结果拆开。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .tool_history import ToolHistory
from .types import Message

if TYPE_CHECKING:  # pragma: no cover - 仅类型检查用
    from .preparation import PreparationInput

__all__ = [
    "DEFAULT_STAGES",
    "INTERRUPTED_TOOL_CONTENT",
    "close_pending_tools",
    "drop_orphan_tools",
    "trim_history",
]

INTERRUPTED_TOOL_CONTENT = "[tool] 上一轮工具调用被中断，没有返回结果。"


def close_pending_tools(payload: "PreparationInput") -> None:
    """给没有结果的 tool_call 补一条占位 tool 消息。"""
    for call_id in ToolHistory.from_messages(payload.messages).unanswered:
        payload.messages.append(
            Message(role="tool", content=INTERRUPTED_TOOL_CONTENT, tool_call_id=call_id)
        )


def drop_orphan_tools(payload: "PreparationInput") -> None:
    """删掉找不到对应 tool_call 的 tool 消息。"""
    call_ids = set(ToolHistory.from_messages(payload.messages).call_ids)
    payload.messages[:] = [
        message
        for message in payload.messages
        if not (message.role == "tool" and message.tool_call_id not in call_ids)
    ]


def trim_history(payload: "PreparationInput") -> None:
    """从头裁剪历史，保证下一步请求不会以孤立的 tool 消息开头。"""
    if payload.max_messages <= 0:
        return
    messages = payload.messages
    while len(messages) > payload.max_messages:
        head = messages.pop(0)
        if head.role == "assistant" and head.tool_calls:
            ids = {call.get("id") for call in head.tool_calls}
            while messages and messages[0].role == "tool" and messages[0].tool_call_id in ids:
                messages.pop(0)
        while messages and messages[0].role == "tool":
            messages.pop(0)


DEFAULT_STAGES: tuple[tuple[str, object], ...] = (
    ("close-pending-tools", close_pending_tools),
    ("drop-orphan-tools", drop_orphan_tools),
    ("trim-history", trim_history),
)

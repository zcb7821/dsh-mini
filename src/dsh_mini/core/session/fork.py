"""会话分叉：复制一份历史，用于重试或分支，不污染原会话。

对照 dsh ``session/fork.ts``。深拷贝 tool_calls 列表很关键——否则两个分支
共享同一个 dict，任何一方改写都会影响另一方。
"""

from __future__ import annotations

from copy import deepcopy
from typing import Sequence

from .types import Message, SessionState, new_session_id

__all__ = ["fork_messages", "fork_state"]


def fork_messages(messages: Sequence[Message]) -> list[Message]:
    """深拷贝消息列表。"""
    return [
        Message(
            role=message.role,
            content=message.content,
            tool_calls=deepcopy(message.tool_calls),
            tool_call_id=message.tool_call_id,
        )
        for message in messages
    ]


def fork_state(state: SessionState) -> SessionState:
    """复制会话状态并换一个新 id（同一个会话的两个分支要能区分）。"""
    return SessionState(
        id=new_session_id(),
        system_prompt=state.system_prompt,
        max_messages=state.max_messages,
        messages=fork_messages(state.messages),
    )

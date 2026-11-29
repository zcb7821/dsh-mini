"""工具调用配对视图：assistant.tool_calls ↔ role=tool 消息。

对照 dsh ``session/tool-history.ts``。DeepSeek / OpenAI 对消息序列有强约束：
assistant 里的每个 tool_call 后面必须有一条 tool_call_id 对应的 tool 消息，
否则下一次请求直接 400。这里把配对关系抽成只读快照，供裁剪与准备阶段复用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Sequence

from .types import Message

__all__ = ["ToolHistory"]


@dataclass(frozen=True)
class ToolHistory:
    """从消息列表里扫描出来的调用 / 结果配对快照。"""

    call_ids: tuple[str, ...] = ()
    result_ids: tuple[str, ...] = ()

    @classmethod
    def from_messages(cls, messages: Sequence[Message] | Iterable[Message]) -> "ToolHistory":
        calls: list[str] = []
        results: list[str] = []
        for message in messages:
            if message.role == "assistant" and message.tool_calls:
                for call in message.tool_calls:
                    call_id = call.get("id")
                    if call_id:
                        calls.append(call_id)
            elif message.role == "tool" and message.tool_call_id:
                results.append(message.tool_call_id)
        return cls(tuple(calls), tuple(results))

    @property
    def unanswered(self) -> list[str]:
        """模型要求调用、但还没有结果的 call id（按出现顺序）。"""
        answered = set(self.result_ids)
        return [call_id for call_id in self.call_ids if call_id not in answered]

    @property
    def orphans(self) -> list[str]:
        """有 tool 消息、但找不到对应 assistant.tool_calls 的 call id。"""
        known = set(self.call_ids)
        return [call_id for call_id in self.result_ids if call_id not in known]

    @property
    def consistent(self) -> bool:
        return not self.unanswered and not self.orphans

"""会话视图：把内部消息投影成发给模型的 API 消息列表。

对照 dsh ``session/surface.ts``。分开的好处是：内部可以保留 tool_calls 等结构，
外部拿到的永远是新构造的 dict，模型适配层不可能顺手改坏会话状态。
"""

from __future__ import annotations

from typing import Callable, Iterable

from .types import Message

__all__ = ["SessionSurface"]

SystemPrompt = str | Callable[[], str]


class SessionSurface:
    """system prompt + 历史消息的只读投影。"""

    def __init__(self, system_prompt: SystemPrompt) -> None:
        self._system_prompt = system_prompt

    @property
    def system_prompt(self) -> str:
        """允许传工厂函数：这样插件可以在请求时再决定提示词（含工具清单）。"""
        if callable(self._system_prompt):
            return self._system_prompt()
        return self._system_prompt

    def project(self, messages: Iterable[Message]) -> list[dict]:
        payload: list[dict] = [{"role": "system", "content": self.system_prompt}]
        payload.extend(message.to_api() for message in messages)
        return payload

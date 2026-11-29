"""会话：内部状态 + API 视图 + 请求准备流水线。

对照 dsh ``session/index.ts``。对外只暴露 Session 一个类，内部分工是：

- ``types``        Message / SessionState（纯数据）
- ``surface``      投影成 API 消息列表
- ``tool_history`` 工具调用配对快照
- ``preparation``  可插拔的准备流水线
- ``prepare``      默认 stage 实现
- ``fork`` / ``ref`` / ``request_header``  分叉、引用、请求元信息
"""

from __future__ import annotations

from typing import Iterable, Sequence

from ...system_prompt import DEFAULT_SYSTEM_PROMPT
from .fork import fork_messages, fork_state
from .preparation import PreparationInput, PreparationPipeline
from .prepare import trim_history
from .surface import SessionSurface, SystemPrompt
from .tool_history import ToolHistory
from .types import Message, SessionState, new_session_id

__all__ = ["Message", "Session", "SessionState", "new_session_id"]


class Session:
    """一段可裁剪、可分叉的对话历史。"""

    def __init__(
        self,
        system_prompt: SystemPrompt = DEFAULT_SYSTEM_PROMPT,
        max_messages: int = 60,
        state: SessionState | None = None,
        pipeline: PreparationPipeline | None = None,
    ) -> None:
        self._state = state or SessionState(system_prompt="", max_messages=max_messages)
        self._surface = SessionSurface(system_prompt)
        self._pipeline = pipeline or PreparationPipeline.default()
        self._turn = 0

    # ------------------------------------------------------------------ 元信息
    @property
    def id(self) -> str:
        return self._state.id

    @property
    def system_prompt(self) -> str:
        return self._surface.system_prompt

    @property
    def max_messages(self) -> int:
        return self._state.max_messages

    @max_messages.setter
    def max_messages(self, value: int) -> None:
        self._state.max_messages = int(value)

    @property
    def turn(self) -> int:
        """已经开始的用户轮次（从 1 起）。"""
        return self._turn

    # ------------------------------------------------------------------ 读取
    @property
    def messages(self) -> list[dict]:
        """带 system prompt 的 API 消息列表（每次返回新对象，避免被外部改写）。"""
        return self._surface.project(self._state.messages)

    def raw(self) -> list[Message]:
        return list(self._state.messages)

    def history(self) -> ToolHistory:
        return ToolHistory.from_messages(self._state.messages)

    def __len__(self) -> int:
        return len(self._state.messages)

    # ------------------------------------------------------------------ 写入
    def add_user(self, text: str) -> None:
        self._turn += 1
        self._state.messages.append(Message(role="user", content=text))

    def add_assistant(self, content: str, tool_calls: Iterable[dict] | None = None) -> None:
        calls = list(tool_calls or [])
        self._state.messages.append(Message(role="assistant", content=content, tool_calls=calls or None))

    def add_tool(self, tool_call_id: str, content: str) -> None:
        self._state.messages.append(Message(role="tool", content=content, tool_call_id=tool_call_id))

    # ------------------------------------------------------------------ 维护
    def clear(self) -> None:
        self._state.messages.clear()
        self._turn = 0

    def trim(self) -> None:
        """限制历史长度；裁剪后不会以孤立的 tool 消息开头（否则 API 会报错）。"""
        trim_history(
            PreparationInput(
                messages=self._state.messages,
                system_prompt=self.system_prompt,
                max_messages=self._state.max_messages,
            )
        )

    def build_request_messages(self, tool_names: Sequence[str] = ()) -> list[dict]:
        """跑一遍准备流水线，返回这一轮真正要发给模型的消息。"""
        prepared = self._pipeline.run(
            PreparationInput(
                messages=fork_messages(self._state.messages),
                system_prompt=self.system_prompt,
                tool_names=tuple(tool_names),
                max_messages=self._state.max_messages,
            )
        )
        return self._surface.project(prepared.messages)

    def fork(self) -> "Session":
        """复制一份会话历史（新 id），用于重试 / 分支。"""
        return Session(state=fork_state(self._state), pipeline=self._pipeline)

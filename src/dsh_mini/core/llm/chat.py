"""模型协议与数据结构（对照 dsh ``src/core/llm`` 的公共部分）。

agent 只依赖 ``chat(messages, tools) -> LLMResponse`` 这一件事，于是：

* 接真实模型时用 :class:`~dsh_mini.core.llm.deepseek.DeepSeekModel`；
* 没 API Key / 没额度时用 :class:`~dsh_mini.core.llm.offline.OfflineModel`，
  仍能完整演示 tool_calls 链路；
* 单元测试里注入脚本化的假模型，不产生任何网络请求。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence

__all__ = [
    "ChatModel",
    "LLMError",
    "LLMResponse",
    "ToolCall",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
]

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    """模型调用失败（鉴权、网络、限流、返回格式异常等）。"""


@dataclass
class ToolCall:
    """模型发起的一次工具调用；``arguments`` 保持 API 原样的 JSON 字符串。"""

    id: str
    name: str
    arguments: str = "{}"

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "ToolCall":
        function = data.get("function") or {}
        return cls(
            id=str(data.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
            name=str(function.get("name") or ""),
            arguments=str(function.get("arguments") or "{}"),
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class LLMResponse:
    """一次模型返回：要么是最终回答，要么是一批工具调用（也可能两者都有）。"""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


class ChatModel(Protocol):
    """agent 需要的最小模型接口。"""

    name: str

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> LLMResponse:  # pragma: no cover - 协议声明
        ...

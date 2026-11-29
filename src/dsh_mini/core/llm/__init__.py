"""LLM 适配层（对照 dsh ``src/core/llm``）。

- ``chat``      协议与数据结构：ChatModel / LLMResponse / ToolCall / LLMError
- ``deepseek``  真实模型：DeepSeek（OpenAI 兼容 /chat/completions）
- ``offline``   离线演示模型：规则模拟工具决策，无网络、无 Key

agent 与主循环只认 ``ChatModel`` 协议，换模型（甚至换成假模型做测试）不用改调用方。
"""

from .chat import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    ChatModel,
    LLMError,
    LLMResponse,
    ToolCall,
)
from .deepseek import DeepSeekModel
from .offline import OfflineModel

__all__ = [
    "ChatModel",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DeepSeekModel",
    "LLMError",
    "LLMResponse",
    "OfflineModel",
    "ToolCall",
]

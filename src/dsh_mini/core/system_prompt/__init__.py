"""系统提示词组装。

对照 dsh ``src/core/system-prompt``：提示词不写死在 agent 循环里，而是单独
一层，方便按预设 / 工具集拼装。
"""

from __future__ import annotations

from typing import Sequence

__all__ = ["DEFAULT_SYSTEM_PROMPT", "build_system_prompt"]

DEFAULT_SYSTEM_PROMPT = (
    "你是 dsh-mini，一个最小形态的插件式 agent（deepseek-harness 课程实验的实现）。\n"
    "规则：\n"
    "1. 需要外部事实、时效信息或网页内容时，先调用工具，再基于工具结果作答，不要凭空编造。\n"
    "2. 工具失败时如实说明，可以换一个工具或调整参数重试一次。\n"
    "3. 回答使用简体中文，简洁准确；引用网页时附上链接。"
)


def build_system_prompt(tool_names: Sequence[str] = ()) -> str:
    """在默认提示词后面补上当前工具清单（工具是插件装载出来的，所以运行时才知道）。"""
    if not tool_names:
        return DEFAULT_SYSTEM_PROMPT
    return (
        DEFAULT_SYSTEM_PROMPT
        + "\n\n当前可调用工具："
        + "、".join(tool_names)
        + "。需要外部信息或计算时优先调用它们，不要假装自己已经查过。"
    )

"""请求准备流水线：发请求前对消息做一遍可插拔的整理。

对照 dsh ``session/preparation.ts`` + ``prepare.ts``。每个 stage 都是
``(payload) -> None`` 的原地修改函数，串起来就得到最终要发给模型的历史。
好处仍然是插件化：想加“压缩旧消息”“注入检索片段”这类能力，只需 ``use()``
一个新 stage，核心代码不动。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Sequence

from .types import Message

__all__ = ["PreparationInput", "PreparationPipeline", "PreparationStage"]


@dataclass
class PreparationInput:
    """一个 stage 能看到的全部上下文。"""

    messages: list[Message] = field(default_factory=list)
    system_prompt: str = ""
    tool_names: tuple[str, ...] = ()
    max_messages: int = 60


PreparationStage = Callable[[PreparationInput], None]


class PreparationPipeline:
    """按注册顺序执行的准备阶段集合。"""

    def __init__(self, stages: Sequence[tuple[str, PreparationStage]] = ()) -> None:
        self._stages: list[tuple[str, PreparationStage]] = list(stages)

    @classmethod
    def default(cls) -> "PreparationPipeline":
        """默认流水线：补齐中断的调用 → 去孤儿的 tool 消息 → 裁剪长度。"""
        from .prepare import DEFAULT_STAGES

        return cls(DEFAULT_STAGES)

    def use(self, name: str, stage: PreparationStage) -> "PreparationPipeline":
        self._stages.append((name, stage))
        return self

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self._stages]

    def run(self, payload: PreparationInput) -> PreparationInput:
        for _name, stage in self._stages:
            stage(payload)
        return payload

"""AgentScope：一次 run() 的生命周期作用域。

对照 dsh 的 scope：把「步数预算 + 事件发射 + 耗时统计」收在一个对象里，
agent 循环只关心下一轮要不要继续，不用自己维护计数器。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

__all__ = ["AgentScope", "ScopeExceeded", "TRACE_LIMIT"]

#: trace 只保留最近这么多条，避免长对话把内存吃掉
TRACE_LIMIT = 200


class ScopeExceeded(RuntimeError):
    """步数预算用尽。"""


@dataclass
class AgentScope:
    session_id: str
    max_steps: int = 6
    on_event: Callable[[str, dict[str, Any]], None] | None = None
    step: int = 0
    started: float = field(default_factory=time.perf_counter)
    trace: list[dict[str, Any]] = field(default_factory=list)

    # ---------------------------------------------------------------- 步数预算
    def begin_step(self) -> int:
        """进入下一步；超出预算时抛 ScopeExceeded（而不是静默 break）。"""
        if self.step >= self.max_steps:
            raise ScopeExceeded(f"已达到最大工具调用步数（{self.max_steps}）")
        self.step += 1
        return self.step

    # -------------------------------------------------------------------- 事件
    def emit(self, kind: str, **data: Any) -> None:
        """记录并转发事件；展示层异常绝不能影响 agent。"""
        payload: dict[str, Any] = dict(data)
        payload.setdefault("session", self.session_id)
        payload.setdefault("step", self.step)
        if len(self.trace) < TRACE_LIMIT:
            self.trace.append({"kind": kind, **payload})
        if self.on_event is None:
            return
        try:
            self.on_event(kind, payload)
        except Exception:  # noqa: BLE001 - 展示层异常不能中断对话
            return

    # -------------------------------------------------------------------- 统计
    @property
    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self.started) * 1000)

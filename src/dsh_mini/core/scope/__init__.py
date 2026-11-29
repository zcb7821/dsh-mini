"""一次 run() 的生命周期作用域：步数预算 + 事件总线 + 耗时统计。

对照 dsh 的 scope：agent 循环只关心下一轮要不要继续，不用自己维护计数器，
也不用关心展示层会不会抛异常。
"""

from .scope import TRACE_LIMIT, AgentScope, ScopeExceeded

__all__ = ["AgentScope", "ScopeExceeded", "TRACE_LIMIT"]

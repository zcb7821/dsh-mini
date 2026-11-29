"""agent 主循环（对照 dsh ``src/core/agent-loop``）。

循环本体在 :mod:`loop`：agent 只持有状态，循环只负责推进，
所以两者可以分别测试、分别替换（例如给 TUI 换一套事件订阅）。
"""

from .loop import run_loop

__all__ = ["run_loop"]

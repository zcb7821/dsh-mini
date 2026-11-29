"""会话插件：把 :class:`Session` 注册成 ``session`` 服务。

它只做「装配」：真正实现在 ``dsh_mini.core.agent.session``。这样核心可以
脱离插件单独测试，插件只负责按配置构造并通过 ``ctx.provide`` 暴露出去。
"""

from __future__ import annotations

from typing import Any

from ..core.agent.session import Message, Session
from ..core.plugin import Context, Plugin
from ..core.system_prompt import build_system_prompt

__all__ = ["Message", "Session", "SessionPlugin"]


class SessionPlugin(Plugin):
    """把 Session 注册为 ``session`` 服务。"""

    name = "session"
    version = "0.1.0"

    def apply(self, ctx: Context) -> None:
        configured: Any = ctx.get_config("system_prompt")
        # 工具清单在装配时还没注册完，所以用工厂函数，等真正发请求时再拼提示词
        system_prompt = configured or (lambda: build_system_prompt(ctx.tools.names()))
        session = Session(
            system_prompt=system_prompt,
            max_messages=int(ctx.get_config("max_messages", 60)),
        )
        ctx.provide("session", session)

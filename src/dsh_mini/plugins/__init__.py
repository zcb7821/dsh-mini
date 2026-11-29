"""插件目录（catalog）：Runtime 按名字装载插件时查这里。

新增插件只需两步：
1. 写一个 :class:`dsh_mini.core.plugin.Plugin` 子类；
2. 在下面的 ``PLUGIN_CATALOG`` 里登记 ``name -> class``。

实验四的 ``web_search`` / ``web_fetch`` 就是这样加进来的，核心代码零改动。
"""

from __future__ import annotations

from typing import Dict, Type

from ..core.plugin import Plugin
from ..core.tools.builtin import BuiltinToolsPlugin
from .session import SessionPlugin
from .web_fetch import WebFetchPlugin
from .web_search import WebSearchPlugin

__all__ = ["PLUGIN_CATALOG", "plugin_names"]

PLUGIN_CATALOG: Dict[str, Type[Plugin]] = {
    SessionPlugin.name: SessionPlugin,
    BuiltinToolsPlugin.name: BuiltinToolsPlugin,
    # 实验四：联网能力，纯插件接入，core 零改动
    WebSearchPlugin.name: WebSearchPlugin,
    WebFetchPlugin.name: WebFetchPlugin,
}


def plugin_names() -> list[str]:
    return sorted(PLUGIN_CATALOG)

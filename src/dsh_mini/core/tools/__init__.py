"""工具层：抽象（base）与注册表（registry）。

内置工具是插件，放在 ``builtin`` 里；这里不导入它，避免
``core.plugin -> core.tools -> builtin -> core.plugin`` 的循环导入。
"""

from .base import Tool, ToolError, ToolResult
from .registry import ToolRegistry, parse_arguments

__all__ = ["Tool", "ToolError", "ToolRegistry", "ToolResult", "parse_arguments"]

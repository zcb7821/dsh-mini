"""工具注册表：插件注册工具，agent 从这里取 schema / 派发调用。"""

from __future__ import annotations

import json
from typing import Any, Mapping

from .base import Tool, ToolError, ToolResult

__all__ = ["ToolRegistry", "parse_arguments"]


class ToolRegistry:
    """工具注册表：插件往里注册，agent 从这里取 schema / 派发调用。"""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool, *, replace: bool = False) -> Tool:
        if tool.name in self._tools and not replace:
            raise ToolError(f"工具已存在: {tool.name}")
        self._tools[tool.name] = tool
        return tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def clear(self) -> None:
        """清空注册表（Runtime.dispose 时调用）。"""
        self._tools.clear()

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ToolError(f"未知工具: {name}（已注册: {', '.join(self.names()) or '无'}）") from exc

    def names(self) -> list[str]:
        return list(self._tools)

    def describe(self) -> list[dict[str, Any]]:
        """给 CLI / TUI 展示用的轻量描述。"""
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "required": list(tool.parameters.get("required") or []),
            }
            for tool in self._tools.values()
        ]

    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    def execute(self, name: str, arguments: Mapping[str, Any] | str | None) -> ToolResult:
        parsed, error = parse_arguments(arguments)
        if error is not None:
            return ToolResult(False, f"[tool:{name}] 参数解析失败: {error}", name, 0, error)
        try:
            tool = self.get(name)
        except ToolError as exc:
            return ToolResult(False, str(exc), name, 0, str(exc))
        return tool.run(parsed)

    # ------------------------------------------------------------ dunder sugar
    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def __iter__(self):
        return iter(self._tools.values())


def parse_arguments(raw: Mapping[str, Any] | str | None) -> tuple[dict[str, Any], str | None]:
    """把模型给出的 arguments（通常是 JSON 字符串）解析成 dict。"""
    if raw is None or raw == "":
        return {}, None
    if isinstance(raw, Mapping):
        return dict(raw), None
    if isinstance(raw, str):
        try:
            value = json.loads(raw or "{}")
        except json.JSONDecodeError as exc:
            return {}, f"非法 JSON: {exc}"
        if not isinstance(value, dict):
            return {}, "参数必须是 JSON 对象"
        return value, None
    return {}, f"不支持的参数类型: {type(raw).__name__}"

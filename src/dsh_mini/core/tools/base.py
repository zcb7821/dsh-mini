"""工具抽象：Tool / ToolResult / ToolError。

对照 dsh：工具由插件通过 ``ctx.tool(...)`` 注册，运行时再把注册表统一导出成
DeepSeek / OpenAI 兼容的 function-calling schema。这里是最小实现，但保留三个
关键约束：

1. 工具的 ``parameters`` 必须是 JSON Schema 的 object —— 模型据此生成参数；
2. 执行前做必填项 / 基础类型校验，错误不抛出而是转成 tool 消息回灌给模型；
3. 注册表是插件之间共享的唯一入口，插件不得绕过它直接调用 handler。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping

__all__ = ["Tool", "ToolError", "ToolResult"]


class ToolError(RuntimeError):
    """工具注册或执行阶段的错误。"""


@dataclass
class ToolResult:
    """工具执行结果；``content`` 会作为 role=tool 的消息回灌给模型。"""

    ok: bool
    content: str
    tool: str = ""
    elapsed_ms: int = 0
    error: str | None = None

    def to_message(self, tool_call_id: str) -> dict[str, Any]:
        return {"role": "tool", "tool_call_id": tool_call_id, "content": self.content}


# JSON Schema 基础类型 -> Python 类型，用于轻量参数校验
_JSON_TYPES: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


@dataclass
class Tool:
    """一个可被模型调用的工具。"""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., Any]

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").isalnum():
            raise ToolError(f"非法工具名: {self.name!r}（只允许字母、数字、下划线）")
        if not isinstance(self.parameters, dict) or self.parameters.get("type") != "object":
            raise ToolError(f"工具 {self.name} 的 parameters 必须是 type=object 的 JSON Schema")

    # ------------------------------------------------------------------ schema
    def schema(self) -> dict[str, Any]:
        """导出为 API 需要的 function schema。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    # -------------------------------------------------------------- validation
    def validate(self, arguments: Mapping[str, Any]) -> None:
        properties: dict[str, Any] = self.parameters.get("properties") or {}
        required = self.parameters.get("required") or []
        missing = [key for key in required if key not in arguments]
        if missing:
            raise ToolError(f"缺少必填参数: {', '.join(missing)}")
        for key, value in arguments.items():
            spec = properties.get(key)
            if not spec:
                # 未声明的参数直接忽略即可，模型有时会多给
                continue
            expected = spec.get("type")
            py_type = _JSON_TYPES.get(expected or "")
            if py_type is not None and not isinstance(value, py_type):
                raise ToolError(f"参数 {key} 期望 {expected}，实际收到 {type(value).__name__}")

    # ----------------------------------------------------------------- execute
    def run(self, arguments: Mapping[str, Any] | None = None) -> ToolResult:
        args = self._declared_only(dict(arguments or {}))
        started = time.perf_counter()
        try:
            self.validate(args)
            output = self.handler(**args)
            content = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False, indent=2)
            return ToolResult(True, content, self.name, elapsed_ms(started))
        except Exception as exc:  # noqa: BLE001 - 工具异常必须回灌给模型而不是中断会话
            message = f"[tool:{self.name}] {type(exc).__name__}: {exc}"
            return ToolResult(False, message, self.name, elapsed_ms(started), str(exc))

    def _declared_only(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """丢弃 schema 未声明的参数：模型偶尔会多给字段，不能让它把 handler 打崩。"""
        properties = self.parameters.get("properties") or {}
        if not properties:
            return {}
        return {key: value for key, value in arguments.items() if key in properties}


def elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)

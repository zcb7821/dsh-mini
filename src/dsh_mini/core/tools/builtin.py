"""内置工具插件：不联网也能验证 agent 的 tool_calls 全链路。

内置工具只需要证明「插件注册工具 → 模型调用 → 结果回灌 → 再生成回答」这条链路
是通的，所以这里放三个纯本地工具：echo（最直接）、now（有真实副作用语义）、
calculator（需要参数校验与安全求值，能顺带演示错误回灌）。
"""

from __future__ import annotations

import ast
import operator
from datetime import datetime

from ..plugin import Context, Plugin

__all__ = ["BuiltinToolsPlugin", "safe_eval"]

# 只允许白名单里的运算符，绝不使用 eval()
_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_CONSTANTS = {"pi": 3.141592653589793, "e": 2.718281828459045}
_FUNCS = {
    name: getattr(__import__("math"), name)
    for name in ("sqrt", "sin", "cos", "tan", "log", "log10", "exp", "fabs", "floor", "ceil")
}


def safe_eval(expression: str) -> float:
    """安全求值数学表达式（AST 白名单，不用 eval）。"""
    if not expression or len(expression) > 200:
        raise ValueError("表达式为空或过长（上限 200 字符）")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误: {exc.msg}") from exc
    return _eval_node(tree.body)


def _eval_node(node: ast.AST) -> float:
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError("只支持数字常量")
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("幂次过大（上限 1000）")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_eval_node(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        func = _FUNCS.get(node.func.id)
        if func is not None:
            return func(*[_eval_node(arg) for arg in node.args])
    raise ValueError("不支持的表达式（仅允许 + - * / // % **、括号、pi/e 与常用数学函数）")


class BuiltinToolsPlugin(Plugin):
    """注册 echo / now / calculator 三个本地工具。"""

    name = "builtin_tools"
    version = "0.1.0"

    def apply(self, ctx: Context) -> None:
        @ctx.tool(
            name="echo",
            description="原样回显文本，用于验证工具调用链路是否通畅",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "要回显的文本"}},
                "required": ["text"],
            },
        )
        def echo(text: str) -> str:
            return f"echo: {text}"

        @ctx.tool(
            name="now",
            description="返回当前本地时间（ISO 8601，含时区）",
            parameters={"type": "object", "properties": {}, "required": []},
        )
        def now() -> str:
            return datetime.now().astimezone().isoformat(timespec="seconds")

        @ctx.tool(
            name="calculator",
            description="计算数学表达式，例如 (1+2)*3、sqrt(16)、2**10",
            parameters={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "description": "数学表达式，不要包含等号或中文"},
                },
                "required": ["expression"],
            },
        )
        def calculator(expression: str) -> str:
            value = float(safe_eval(expression))
            return f"{expression} = {value:g}"

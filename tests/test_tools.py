"""实验三：工具注册表 / 参数校验 / 安全求值的单元测试。"""

from __future__ import annotations

import pytest

from dsh_mini.core.tools.builtin import safe_eval
from dsh_mini.core.tools.base import Tool, ToolError
from dsh_mini.core.tools.registry import ToolRegistry, parse_arguments


def make_tool() -> Tool:
    return Tool(
        name="add",
        description="加法",
        parameters={
            "type": "object",
            "properties": {"a": {"type": "number"}, "b": {"type": "number"}},
            "required": ["a", "b"],
        },
        handler=lambda a, b: a + b,
    )


def test_schema_matches_function_calling_format():
    schema = make_tool().schema()

    assert schema["type"] == "function"
    assert schema["function"]["name"] == "add"
    assert schema["function"]["parameters"]["required"] == ["a", "b"]


def test_invalid_tool_name_rejected():
    with pytest.raises(ToolError, match="非法工具名"):
        Tool(name="bad name", description="", parameters={"type": "object"}, handler=lambda: None)


def test_missing_required_argument_returns_error_result():
    result = make_tool().run({"a": 1})

    assert result.ok is False
    assert "缺少必填参数: b" in result.content
    assert result.error


def test_wrong_argument_type_returns_error_result():
    result = make_tool().run({"a": "1", "b": 2})

    assert result.ok is False
    assert "期望 number" in result.content


def test_extra_arguments_are_ignored():
    result = make_tool().run({"a": 1, "b": 2, "c": 3})

    assert result.ok is True
    assert result.content == "3"


def test_non_string_output_is_serialized_as_json():
    tool = Tool(
        name="obj",
        description="返回 dict",
        parameters={"type": "object", "properties": {}},
        handler=lambda: {"ok": True, "中文": "值"},
    )

    result = tool.run({})

    assert result.ok is True
    assert '"ok": true' in result.content
    assert "中文" in result.content


def test_tool_exception_is_captured_not_raised():
    def boom():
        raise ValueError("炸了")

    tool = Tool(name="boom", description="", parameters={"type": "object", "properties": {}}, handler=boom)
    result = tool.run({})

    assert result.ok is False
    assert "ValueError: 炸了" in result.content


def test_registry_duplicate_registration_requires_replace_flag():
    registry = ToolRegistry()
    registry.register(make_tool())

    with pytest.raises(ToolError, match="工具已存在"):
        registry.register(make_tool())

    registry.register(make_tool(), replace=True)
    assert len(registry) == 1


def test_registry_execute_parses_json_string_arguments():
    registry = ToolRegistry()
    registry.register(make_tool())

    result = registry.execute("add", '{"a": 2, "b": 5}')

    assert result.ok is True
    assert result.content == "7"


def test_registry_execute_reports_bad_json_and_unknown_tool():
    registry = ToolRegistry()
    registry.register(make_tool())

    bad_json = registry.execute("add", "{a: 1}")
    assert bad_json.ok is False
    assert "参数解析失败" in bad_json.content

    unknown = registry.execute("nope", "{}")
    assert unknown.ok is False
    assert "未知工具" in unknown.content


def test_parse_arguments_variants():
    assert parse_arguments(None) == ({}, None)
    assert parse_arguments({"a": 1}) == ({"a": 1}, None)
    assert parse_arguments("[1, 2]")[1] is not None
    assert parse_arguments(42)[1] is not None


def test_tool_result_to_message():
    message = make_tool().run({"a": 1, "b": 1}).to_message("call_1")

    assert message == {"role": "tool", "tool_call_id": "call_1", "content": "2"}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [("1 + 2 * 3", 7), ("(1+2)*3", 9), ("2 ** 10", 1024), ("sqrt(16)", 4), ("-3 + 1", -2)],
)
def test_safe_eval_allows_arithmetic(expression, expected):
    assert safe_eval(expression) == expected


@pytest.mark.parametrize(
    "expression",
    ["__import__('os').system('dir')", "open('x')", "a.b", "1; 2", "lambda: 1"],
)
def test_safe_eval_blocks_dangerous_expressions(expression):
    with pytest.raises(ValueError):
        safe_eval(expression)

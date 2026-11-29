"""实验三：插件内核（Runtime / Context / Plugin）的单元测试。"""

from __future__ import annotations

import pytest

from dsh_mini.core.plugin import Plugin, PluginError, Runtime

EVENTS: list[str] = []


class GreeterPlugin(Plugin):
    """提供 greeting 服务并注册 greet 工具。"""

    name = "greeter"
    version = "1.2.3"

    def apply(self, ctx):
        ctx.provide("greeting", "hello")

        @ctx.tool(
            name="greet",
            description="打招呼",
            parameters={
                "type": "object",
                "properties": {"who": {"type": "string"}},
                "required": ["who"],
            },
        )
        def greet(who: str) -> str:
            return f"hello {who}"


class DependentPlugin(Plugin):
    """依赖 greeting 服务。"""

    name = "dependent"
    inject = ("greeting",)

    def apply(self, ctx):
        ctx.provide("dependent_value", ctx.require("greeting") + "!")


class DupGreeterPlugin(Plugin):
    """故意重复提供 greeting，用于验证冲突检测。"""

    name = "dup_greeter"

    def apply(self, ctx):
        ctx.provide("greeting", "hi")


class TeardownPlugin(Plugin):
    """记录卸载回调顺序。"""

    name = "teardown"

    def apply(self, ctx):
        ctx.on_dispose(lambda: EVENTS.append("dispose"))

    def teardown(self, ctx):
        EVENTS.append("teardown")


def make_runtime() -> Runtime:
    catalog = {cls.name: cls for cls in (GreeterPlugin, DependentPlugin, DupGreeterPlugin, TeardownPlugin)}
    return Runtime(catalog)


def test_load_registers_service_and_tool():
    runtime = make_runtime()
    runtime.load("greeter")

    assert runtime.loaded() == ["greeter"]
    assert runtime.services["greeting"] == "hello"
    assert runtime.service_owner("greeting") == "greeter"
    assert "greet" in runtime.tools
    assert runtime.tools.execute("greet", {"who": "dsh"}).content == "hello dsh"


def test_load_is_idempotent():
    runtime = make_runtime()
    first = runtime.load("greeter")
    second = runtime.load("greeter")

    assert first is second
    assert runtime.loaded() == ["greeter"]


def test_unknown_plugin_raises():
    runtime = make_runtime()
    with pytest.raises(PluginError, match="未知插件"):
        runtime.load("nope")


def test_missing_dependency_raises():
    runtime = make_runtime()
    with pytest.raises(PluginError, match="缺少依赖服务: greeting"):
        runtime.load("dependent")

    # 先装依赖再装它就好了 —— 这正是 preset 顺序的意义
    runtime.load("greeter")
    runtime.load("dependent")
    assert runtime.services["dependent_value"] == "hello!"


def test_service_conflict_raises():
    runtime = make_runtime()
    runtime.load("greeter")
    with pytest.raises(PluginError, match="已由插件 'greeter' 提供"):
        runtime.load("dup_greeter")


def test_dispose_calls_plugin_hooks_in_reverse_order():
    EVENTS.clear()
    runtime = make_runtime()
    runtime.load("greeter")
    runtime.load("teardown")

    runtime.dispose()

    assert EVENTS == ["dispose", "teardown"]
    assert runtime.loaded() == []
    assert runtime.services == {}
    assert len(runtime.tools) == 0


def test_context_config_is_passed_to_plugin():
    captured = {}

    class ConfigPlugin(Plugin):
        name = "config_plugin"

        def apply(self, ctx):
            captured.update(ctx.config)

    runtime = Runtime({ConfigPlugin.name: ConfigPlugin})
    runtime.load("config_plugin", {"max_results": 7})

    assert captured == {"max_results": 7}

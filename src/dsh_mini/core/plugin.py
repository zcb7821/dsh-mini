"""最小插件内核（dsh core 的 Python 复刻）。

dsh 建立在 Cordis 之上，核心口号是 "everything is a plugin"。剥掉依赖注入框架
之后，最小的骨架其实只有三个角色：

``Plugin``
    可装载单元。声明 ``name``（注册表里的键）、``inject``（依赖哪些服务）、
    ``apply(ctx)``（装载时做什么）、``teardown(ctx)``（卸载时回收什么）。

``Context``
    插件与宿主之间的唯一通道。插件只能通过它拿到工具注册表、配置、日志，
    以及用 ``provide()`` 暴露服务给别的插件。dsh 里这叫 ctx，思想完全一致。

``Runtime``
    插件管理器。负责：注册表、依赖检查、幂等装载（同名插件只装一次）、
    逆序卸载。preset 只是"按顺序把一串插件交给它"。

这样设计的好处：web_search / web_fetch 这类联网能力不需要改任何核心代码，
写成插件再用 preset 装配即可 —— 这正是 dsh 想表达的扩展方式。
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from .tools.base import Tool
from .tools.registry import ToolRegistry

__all__ = ["Plugin", "Context", "Runtime", "PluginError"]


class PluginError(RuntimeError):
    """插件装载失败：未知插件、缺依赖、服务冲突等。"""


class Plugin:
    """插件基类：子类只需覆写 ``apply``。"""

    #: 插件名，必须与 Runtime 注册表里的键一致
    name: str = ""
    #: 依赖的服务名（如 ("session",)）；装载前会检查是否已提供
    inject: Sequence[str] = ()
    #: 语义化版本，便于 plugin 列表展示
    version: str = "0.1.0"

    def apply(self, ctx: "Context") -> None:
        raise NotImplementedError(f"{type(self).__name__}.apply() 未实现")

    def teardown(self, ctx: "Context") -> None:
        """默认无资源需要释放；有网络客户端/线程的插件应覆写。"""
        return None


class Context:
    """插件上下文：插件能看到的全部宿主能力都在这里。"""

    def __init__(self, runtime: "Runtime", name: str, config: Mapping[str, Any] | None = None) -> None:
        self.runtime = runtime
        self.name = name
        self.tools = runtime.tools
        self.config: dict[str, Any] = dict(config or {})
        self.console = runtime.console
        self._services = runtime.services
        self._disposers: list[Callable[[], None]] = []

    # --------------------------------------------------------------- services
    def provide(self, service: str, value: Any) -> None:
        """向其他插件暴露服务（dsh 中的 ctx.provide）。"""
        if service in self._services:
            owner = self.runtime.service_owner(service)
            raise PluginError(f"服务 {service!r} 已由插件 {owner!r} 提供，{self.name!r} 不能重复提供")
        self._services[service] = value
        self.runtime._register_service_owner(service, self.name)

    def require(self, service: str) -> Any:
        """取用其他插件提供的服务，缺失时给出可定位的错误。"""
        if service not in self._services:
            raise PluginError(
                f"插件 {self.name!r} 依赖的服务 {service!r} 尚未提供；"
                f"请先装载提供它的插件（当前已有: {', '.join(sorted(self._services)) or '无'}）"
            )
        return self._services[service]

    # ------------------------------------------------------------------ tools
    def tool(
        self,
        *,
        name: str,
        description: str,
        parameters: Mapping[str, Any] | None = None,
        replace: bool = False,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """装饰器：把一个函数注册成模型可调用的工具。

        用法::

            @ctx.tool(name="echo", description="回显")
            def echo(text: str) -> str:
                return f"echo: {text}"
        """

        schema = dict(parameters or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        schema.setdefault("required", [])

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.tools.register(
                Tool(name=name, description=description, parameters=schema, handler=fn),
                replace=replace,
            )
            return fn

        return decorator

    # --------------------------------------------------------------- lifecycle
    def on_dispose(self, fn: Callable[[], None]) -> None:
        """注册资源回收回调（逆序执行），用于 httpx 客户端之类。"""
        self._disposers.append(fn)

    def dispose(self) -> None:
        for fn in reversed(self._disposers):
            try:
                fn()
            except Exception:  # noqa: BLE001 - 卸载阶段不允许把整个进程带崩
                continue

    # ------------------------------------------------------------- sub-plugins
    def plugin(self, name: str, config: Mapping[str, Any] | None = None) -> "Context":
        """装载子插件（对应 dsh 的 ctx.plugin(...)），支持链式调用。"""
        self.runtime.load(name, config)
        return self

    # ------------------------------------------------------------------- utils
    def get_config(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<Context plugin={self.name!r} tools={len(self.tools)}>"


class Runtime:
    """插件运行时 / 管理器。"""

    def __init__(self, catalog: Mapping[str, type[Plugin]] | None = None, console: Any = None) -> None:
        self.catalog: dict[str, type[Plugin]] = dict(catalog or {})
        self.tools = ToolRegistry()
        self.services: dict[str, Any] = {}
        self.console = console
        self._plugins: dict[str, Plugin] = {}
        self._contexts: dict[str, Context] = {}
        self._order: list[str] = []
        self._service_owner: dict[str, str] = {}

    # ---------------------------------------------------------------- catalog
    def register_plugin_class(self, cls: type[Plugin]) -> None:
        if not getattr(cls, "name", ""):
            raise PluginError(f"{cls.__name__} 未声明 name")
        self.catalog[cls.name] = cls

    def available(self) -> list[str]:
        return sorted(self.catalog)

    # ------------------------------------------------------------------- load
    def load(self, name: str, config: Mapping[str, Any] | None = None) -> Plugin:
        """装载插件；同名重复装载是幂等的（返回已装载实例）。"""
        if name in self._plugins:
            return self._plugins[name]

        cls = self.catalog.get(name)
        if cls is None:
            raise PluginError(f"未知插件 {name!r}；可用插件: {', '.join(self.available()) or '(空)'}")

        plugin = cls()
        if not plugin.name:
            raise PluginError(f"{cls.__name__}.name 未声明")
        if plugin.name != name:
            raise PluginError(f"插件名不一致：catalog={name!r}, class={plugin.name!r}")

        missing = [dep for dep in plugin.inject if dep not in self.services]
        if missing:
            raise PluginError(
                f"插件 {name!r} 缺少依赖服务: {', '.join(missing)}；"
                "请调整 preset 中的插件顺序或先装载依赖插件"
            )

        ctx = Context(self, name, config)
        plugin.apply(ctx)

        self._plugins[name] = plugin
        self._contexts[name] = ctx
        self._order.append(name)
        return plugin

    def load_preset(self, preset: Any) -> list[str]:
        """按 preset 顺序装载插件，返回装载后的插件名列表。"""
        for name in preset.plugins:
            self.load(name, preset.config_for(name))
        return self.loaded()

    # ---------------------------------------------------------------- queries
    def loaded(self) -> list[str]:
        return list(self._order)

    def is_loaded(self, name: str) -> bool:
        return name in self._plugins

    def get(self, name: str) -> Plugin:
        try:
            return self._plugins[name]
        except KeyError as exc:
            raise PluginError(f"插件 {name!r} 尚未装载") from exc

    def context(self, name: str) -> Context:
        try:
            return self._contexts[name]
        except KeyError as exc:
            raise PluginError(f"插件 {name!r} 尚未装载") from exc

    def service_owner(self, service: str) -> str:
        return self._service_owner.get(service, "?")

    def _register_service_owner(self, service: str, owner: str) -> None:
        self._service_owner[service] = owner

    # --------------------------------------------------------------- teardown
    def dispose(self) -> None:
        """逆序卸载：先执行插件的 dispose 回调，再调用 teardown()。"""
        for name in reversed(self._order):
            ctx = self._contexts.get(name)
            plugin = self._plugins.get(name)
            if ctx is not None:
                ctx.dispose()
            if plugin is not None and ctx is not None:
                try:
                    plugin.teardown(ctx)
                except Exception:  # noqa: BLE001
                    continue
        self._order.clear()
        self._plugins.clear()
        self._contexts.clear()
        self._service_owner.clear()
        self.services.clear()
        self.tools.clear()

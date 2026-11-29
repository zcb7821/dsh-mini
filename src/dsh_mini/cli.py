"""命令行入口（typer）。

    dsh-mini chat     --preset web        # 进入命令行聊天（实验四主场景）
    dsh-mini chat     --offline           # 无 API Key 时演示工具链路
    dsh-mini presets                      # 列出预设
    dsh-mini plugins                      # 列出插件目录
    dsh-mini tools    --preset web        # 列出某预设下的工具
    dsh-mini call web_search '{"query": "deepseek harness"}'   # 直接调工具调试
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Optional

import typer
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from .core.agent.agent_loop import Agent
from .core.agent.llm import DeepSeekModel, LLMError, OfflineModel
from .core.plugin import PluginError, Runtime
from .plugins import PLUGIN_CATALOG
from .presets import get_preset, list_presets

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="dsh-mini —— 最小形态的插件式 agent（实验三 / 实验四）",
)
console = Console()

PROJECT_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").exists())


def _load_env() -> None:
    """依次尝试当前目录与项目根目录的 .env（后者优先被找到时不覆盖已有变量）。"""
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    load_dotenv(Path.cwd() / ".env", override=False)


def build_runtime(preset_name: str) -> tuple[Runtime, Any]:
    """按预设装配插件，返回 (runtime, preset)。"""
    preset = get_preset(preset_name)
    runtime = Runtime(PLUGIN_CATALOG, console=console)
    runtime.load_preset(preset)
    return runtime, preset


def build_model(model: Optional[str], offline: bool):
    if offline:
        return OfflineModel()
    return DeepSeekModel(model=model)


def main() -> None:
    """console_scripts 入口：先修好 Windows 控制台编码，避免中文乱码。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    app()


@app.command("chat")
def chat(
    preset: str = typer.Option("web", "--preset", "-p", help="插件预设：minimal / web / research"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="模型名，默认读 DSH_MIN_MODEL 或 deepseek-chat"),
    offline: bool = typer.Option(False, "--offline", help="使用离线演示模型（无需 API Key）"),
    max_steps: int = typer.Option(6, "--max-steps", help="单轮最大工具调用步数"),
) -> None:
    """进入命令行聊天（TUI）。"""
    _load_env()
    try:
        runtime, active_preset = build_runtime(preset)
    except (PluginError, ValueError) as exc:
        console.print(f"[red]预设加载失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    try:
        llm = build_model(model, offline)
    except LLMError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        console.print("[yellow]已自动切换到离线演示模式。[/yellow]")
        llm = OfflineModel()

    agent = Agent(
        model=llm,
        session=runtime.services["session"],
        tools=runtime.tools,
        max_steps=max_steps,
    )

    from .tui import ChatTUI

    tui = ChatTUI(
        agent=agent,
        runtime=runtime,
        preset=active_preset,
        model_name=getattr(llm, "name", "?"),
        console=console,
    )
    agent.on_event = tui.on_event
    try:
        tui.run()
    finally:
        runtime.dispose()
        close = getattr(llm, "close", None)
        if callable(close):
            close()


@app.command("presets")
def presets_command() -> None:
    """列出所有预设及其插件组合。"""
    table = Table(title="presets", border_style="cyan")
    table.add_column("预设", style="bold")
    table.add_column("说明")
    table.add_column("插件", style="dim")
    for preset in list_presets():
        table.add_row(preset.name, preset.description, " → ".join(preset.plugins))
    console.print(table)


@app.command("plugins")
def plugins_command() -> None:
    """列出插件目录（可被 preset 装载的插件）。"""
    table = Table(title="插件目录", border_style="cyan")
    table.add_column("插件", style="bold")
    table.add_column("版本", style="dim")
    table.add_column("依赖服务", style="dim")
    for name in sorted(PLUGIN_CATALOG):
        cls = PLUGIN_CATALOG[name]
        doc = (cls.__doc__ or "").strip().splitlines()[0] if cls.__doc__ else "-"
        table.add_row(name, getattr(cls, "version", "-"), ", ".join(getattr(cls, "inject", ()) or ()) or "-")
        table.add_row("", "", f"[dim]{doc}[/dim]")
    console.print(table)


@app.command("tools")
def tools_command(
    preset: str = typer.Option("web", "--preset", "-p", help="查看该预设下注册的工具"),
) -> None:
    """列出某预设装载后注册的工具（含 JSON Schema 参数）。"""
    _load_env()
    try:
        runtime, active = build_runtime(preset)
    except (PluginError, ValueError) as exc:
        console.print(f"[red]预设加载失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    table = Table(title=f"tools @ preset={active.name}", border_style="cyan")
    table.add_column("工具", style="bold")
    table.add_column("说明")
    table.add_column("必填参数", style="dim")
    for item in runtime.tools.describe():
        table.add_row(item["name"], item["description"], ", ".join(item["required"]) or "-")
    console.print(table)

    for schema in runtime.tools.schemas():
        console.print_json(json.dumps(schema, ensure_ascii=False))


@app.command("call")
def call_command(
    tool: str = typer.Argument(..., help="工具名，例如 web_search"),
    arguments: str = typer.Argument(
        "{}",
        help='JSON 参数；写 - 表示从标准输入读取（Windows PowerShell 下引号容易被吞，推荐）',
    ),
    preset: str = typer.Option("web", "--preset", "-p"),
) -> None:
    """不经过模型，直接调用某个工具（联调 / 演示用）。"""
    _load_env()
    if arguments == "-":
        arguments = sys.stdin.read()
    try:
        runtime, _ = build_runtime(preset)
    except (PluginError, ValueError) as exc:
        console.print(f"[red]预设加载失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    result = runtime.tools.execute(tool, arguments)
    if result.ok:
        console.print(result.content)
    else:
        console.print(f"[red]{result.content}[/red]")
        runtime.dispose()
        raise typer.Exit(code=1)
    runtime.dispose()


if __name__ == "__main__":  # pragma: no cover
    main()

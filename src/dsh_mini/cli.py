"""命令行入口（typer）。

    dsh-mini chat     --preset web        # 进入命令行聊天
    dsh-mini chat     --preset media      # 找梗图 / GIF 专用预设
    dsh-mini chat     --offline           # 无 API Key 时演示工具链路
    dsh-mini ask      "奶娃闪身步是什么梗" -p web   # 无人值守：一问一答，stdout 只有答案
    dsh-mini presets                      # 列出预设
    dsh-mini plugins                      # 列出插件目录
    dsh-mini tools    --preset web        # 列出某预设下的工具
    dsh-mini call web_search '{"query": "deepseek harness"}'   # 直接调工具调试
    dsh-mini call web_images '{"query": "奶娃闪身步gif图片链接"}'
    dsh-mini call web_images "@args.json" -p media              # 参数从 UTF-8 文件读（Windows 最稳）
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

from .core.agent import Agent
from .core.llm import DeepSeekModel, LLMError, OfflineModel
from .core.plugin import PluginError, Runtime
from .plugins import PLUGIN_CATALOG
from .presets import get_preset, list_presets

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="dsh-mini —— 最小形态的插件式 agent",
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


def _read_stdin_text() -> str:
    """读标准输入，并按常见编码兜底解码。

    Windows 上 ``'{"query": "中文"}' | python -m dsh_mini call ... -`` 走的是
    控制台代码页（简体中文系统为 GBK/936），不是 UTF-8；直接 ``sys.stdin.read()``
    会抛 ``UnicodeDecodeError`` 或者读出乱码。所以先拿原始字节，再逐个编码试。
    """
    buffer = getattr(sys.stdin, "buffer", None)
    if buffer is None:  # 被替换成纯文本流（测试 / 某些嵌入场景）
        return sys.stdin.read()
    raw = buffer.read()
    for encoding in ("utf-8-sig", "gbk", "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")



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
    preset: str = typer.Option("web", "--preset", "-p", help="插件预设：minimal / web / research / media"),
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


@app.command("ask")
def ask_command(
    question: str = typer.Argument(
        "-",
        help="问题文本；写 -（或不写）表示从标准输入读取，方便被评测脚本 / 管道直接调用",
    ),
    preset: str = typer.Option("web", "--preset", "-p", help="插件预设：minimal / web / research / media"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="模型名，默认读 DSH_MIN_MODEL 或 deepseek-chat"),
    offline: bool = typer.Option(False, "--offline", help="使用离线演示模型（无需 API Key）"),
    max_steps: int = typer.Option(8, "--max-steps", help="单轮最大工具调用步数"),
    trace: bool = typer.Option(False, "--trace", help="把工具调用过程打到 stderr，stdout 只留答案"),
) -> None:
    """无人值守模式：一个问题进，一段答案出（stdout 只有最终答案）。"""
    _load_env()
    err = Console(stderr=True, width=110)

    try:
        active_preset = get_preset(preset)
    except ValueError as exc:
        err.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    llm = None
    runtime = Runtime(PLUGIN_CATALOG, console=err)
    try:
        runtime.load_preset(active_preset)
    except PluginError as exc:
        err.print(f"[red]预设加载失败：{exc}[/red]")
        raise typer.Exit(code=1) from exc

    try:
        try:
            llm = build_model(model, offline)
        except LLMError as exc:
            err.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from exc

        text = _read_stdin_text().strip() if question in ("-", "") else question.strip()
        if not text:
            err.print("[red]问题是空的：写到参数里，或用 - 从标准输入读。[/red]")
            raise typer.Exit(code=2)

        agent = Agent(
            model=llm,
            session=runtime.services["session"],
            tools=runtime.tools,
            max_steps=max_steps,
        )
        if trace:

            def on_event(event) -> None:
                if event.kind == "tool_call":
                    err.print(f"[cyan]→ {event.data['name']}[/cyan] {event.data['arguments']}")
                elif event.kind == "tool_result":
                    detail = str(event.data["content"]).replace("\n", " ")[:200]
                    err.print(f"[green]← {event.data['name']}[/green] {event.data['elapsed_ms']}ms {detail}")

            agent.on_event = on_event

        answer = agent.run(text)
        sys.stdout.write((answer or "").strip() + "\n")
        sys.stdout.flush()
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
        help=(
            "JSON 参数；写 - 表示从标准输入读取，@文件 表示从 UTF-8 JSON 文件读取"
            "（Windows 下中文关键词推荐用这两种，直接写在命令行里引号容易被吞）"
        ),
    ),
    preset: str = typer.Option("web", "--preset", "-p"),
) -> None:
    """不经过模型，直接调用某个工具（联调 / 演示用）。"""
    _load_env()
    if arguments == "-":
        arguments = _read_stdin_text()
    elif arguments.startswith("@"):
        path = Path(arguments[1:]).expanduser()
        if not path.is_file():
            console.print(f"[red]参数文件不存在：{path}[/red]")
            raise typer.Exit(code=1)
        arguments = path.read_text(encoding="utf-8-sig")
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

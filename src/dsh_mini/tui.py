"""命令行聊天界面：prompt_toolkit 负责输入，rich 负责渲染。

对照 dsh：dsh 有 ``dsh web`` 网页端和终端端；这里只做终端端（TUI），
但保留了同样的三块信息：当前 preset / 已装载插件 / 已注册工具。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from .core.agent import Agent, AgentEvent
from .core.plugin import Runtime
from .presets import Preset

__all__ = ["ChatTUI"]

COMMANDS = ["/help", "/tools", "/plugins", "/preset", "/clear", "/exit"]

HELP_TEXT = """\
[bold]可用命令[/bold]
  /help      显示本帮助
  /tools     列出当前已注册工具（模型可调用的）
  /plugins   列出当前已装载插件
  /preset    查看当前预设的插件组合与配置
  /clear     清空对话历史（保留 system prompt）
  /exit      退出（Ctrl+C / Ctrl+D 同样有效）

直接输入问题即可与 agent 对话；它会自行决定是否调用 web_search / web_fetch。
"""


class ChatTUI:
    def __init__(
        self,
        agent: Agent,
        runtime: Runtime,
        preset: Preset,
        model_name: str = "?",
        console: Console | None = None,
    ) -> None:
        self.agent = agent
        self.runtime = runtime
        self.preset = preset
        self.model_name = model_name
        self.console = console or Console()
        self._history_file = Path.home() / ".dsh_mini_history"

    # ------------------------------------------------------------------- 展示
    def banner(self) -> None:
        tools = ", ".join(self.runtime.tools.names()) or "（无）"
        info = Table.grid(padding=(0, 2))
        info.add_column(style="cyan", no_wrap=True)
        info.add_column(style="white")
        info.add_row("preset", self.preset.name)
        info.add_row("model", self.model_name)
        info.add_row("plugins", ", ".join(self.runtime.loaded()) or "（无）")
        info.add_row("tools", tools)
        self.console.print(
            Panel(
                info,
                title="[bold cyan]dsh-mini[/bold cyan] 最小形态插件式 agent",
                subtitle="输入 /help 查看命令，/exit 退出",
                border_style="cyan",
            )
        )

    def on_event(self, event: AgentEvent) -> None:
        data = event.data
        if event.kind == "tool_call":
            args = data.get("arguments") or "{}"
            if len(args) > 200:
                args = args[:200] + "…"
            self.console.print(f"[magenta]→ 调用工具[/magenta] [bold]{data.get('name')}[/bold] {args}")
        elif event.kind == "tool_result":
            status = "[green]成功[/green]" if data.get("ok") else "[red]失败[/red]"
            body = (data.get("content") or "").strip().replace("\n", " ")
            if len(body) > 300:
                body = body[:300] + "…"
            self.console.print(
                f"[magenta]← {data.get('name')}[/magenta] {status} "
                f"[dim]({data.get('elapsed_ms')} ms)[/dim] {body}"
            )
        elif event.kind == "assistant" and data.get("content"):
            self.console.print(f"[dim italic]{data['content']}[/dim italic]")

    # --------------------------------------------------------------- 命令处理
    def handle_command(self, line: str) -> bool:
        """返回 False 表示退出。"""
        command = line.strip().lower()
        if command in ("/exit", "/quit", "/q"):
            return False
        if command == "/help":
            self.console.print(HELP_TEXT)
        elif command == "/tools":
            table = Table(title="已注册工具", border_style="cyan")
            table.add_column("工具", style="bold")
            table.add_column("说明")
            table.add_column("必填参数", style="dim")
            for item in self.runtime.tools.describe():
                table.add_row(item["name"], item["description"], ", ".join(item["required"]) or "-")
            self.console.print(table)
        elif command == "/plugins":
            table = Table(title="已装载插件", border_style="cyan")
            table.add_column("插件", style="bold")
            table.add_column("依赖服务", style="dim")
            for name in self.runtime.loaded():
                plugin = self.runtime.get(name)
                table.add_row(name, ", ".join(plugin.inject) or "-")
            self.console.print(table)
        elif command == "/preset":
            self.console.print(
                Panel(
                    json.dumps(self.preset.as_dict(), ensure_ascii=False, indent=2),
                    title=f"preset: {self.preset.name}",
                    border_style="cyan",
                )
            )
        elif command == "/clear":
            self.agent.session.clear()
            self.console.print("[yellow]已清空对话历史。[/yellow]")
        else:
            self.console.print("[red]未知命令，输入 /help 查看帮助。[/red]")
        return True

    # ------------------------------------------------------------------- 主循环
    def _make_ask(self) -> Callable[[], str]:
        """交互终端用 prompt_toolkit（补全 + 历史），管道 / 无控制台时退化成 input()。"""
        # Windows 独立控制台 / 某些终端下 prompt_toolkit 会抢走退格键（删除键）处理，
        # 表现为按了没反应，个别键序列还会抛异常导致窗口闪退。
        # DSH_SIMPLE_INPUT=1 时直接用系统原生 input()，退格键交给控制台，稳定可靠。
        if os.environ.get("DSH_SIMPLE_INPUT", "").strip() == "1":
            return lambda: input("你 > ")
        try:
            session: PromptSession[str] = PromptSession(
                history=FileHistory(str(self._history_file)),
                completer=WordCompleter(COMMANDS, ignore_case=True),
            )
        except Exception as exc:  # noqa: BLE001 - 非 tty（CI / 管道）时 prompt_toolkit 会抛
            self.console.print(f"[dim]（当前不是交互终端：{type(exc).__name__}，退化为逐行读取）[/dim]")
            return lambda: input("你 > ")
        return lambda: session.prompt("你 > ")

    def run(self) -> None:
        self.banner()
        ask = self._make_ask()
        while True:
            try:
                line = ask()
            except KeyboardInterrupt:
                self.console.print("\n[yellow]（Ctrl+C）继续输入，/exit 退出[/yellow]")
                continue
            except EOFError:
                self.console.print("\n再见。")
                return
            except Exception as exc:  # noqa: BLE001 - 脏终端下 prompt_toolkit 会抛各种异常
                # 关键兜底：prompt_toolkit 在部分 Windows 控制台会抛异常导致进程闪退。
                # 一旦发生，永久切到原生 input()（退格键正常），而不是让窗口崩掉。
                self.console.print(
                    f"[yellow]（输入组件异常 {type(exc).__name__}，已切换到兼容输入模式）[/yellow]"
                )
                ask = lambda: input("你 > ")
                continue

            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                if not self.handle_command(line):
                    self.console.print("再见。")
                    return
                continue

            try:
                with self.console.status("[dim]思考中…[/dim]", spinner="dots"):
                    answer: Any = self.agent.run(line)
            except KeyboardInterrupt:
                self.console.print("[yellow]已中断本轮请求。[/yellow]")
                continue

            self.console.print(
                Panel(
                    Markdown(str(answer)),
                    title="[bold]dsh-mini[/bold]",
                    border_style="green",
                    padding=(0, 1),
                )
            )

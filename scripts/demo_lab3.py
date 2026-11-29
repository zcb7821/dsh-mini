"""录制实验三的 TUI 界面，导出 HTML / SVG（可再转 PNG 截图）。

全程离线：使用 OfflineModel + minimal 预设，不访问网络、不需要 API Key。

    python scripts/demo_lab3.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rich.console import Console  # noqa: E402
from rich.markdown import Markdown  # noqa: E402
from rich.panel import Panel  # noqa: E402
from rich.terminal_theme import SVG_EXPORT_THEME  # noqa: E402

from dsh_mini.core.agent import Agent  # noqa: E402
from dsh_mini.core.llm import OfflineModel  # noqa: E402
from dsh_mini.core.plugin import Runtime  # noqa: E402
from dsh_mini.plugins import PLUGIN_CATALOG  # noqa: E402
from dsh_mini.presets import get_preset  # noqa: E402
from dsh_mini.tui import ChatTUI  # noqa: E402

OUT = ROOT / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)

QUESTIONS = [
    "现在几点了？",
    "帮我算一下 (12+8)*3/5 等于多少",
    "请回显这段文字：实验三链路已通",
]

# 覆盖 rich HTML 导出里的 `Menlo/Consolas` 字体栈：SimSun 的 ASCII 是半角、
# 汉字是全角（1:2），正好等于终端单元格；框线字符也能首尾相连。
# line-height 给足：粗体/斜体的中文字形比行盒高，1.3 会压到下一行。
_EXTRA_CSS = """<style>
html, body { margin: 0; padding: 0; }
pre, pre code, pre span {
    font-family: "SimSun", "NSimSun", monospace !important;
    font-size: 15px;
    line-height: 1.6;
}
pre { padding: 20px 24px; }
</style>
"""



def main() -> Path:
    console = Console(record=True, width=110)
    preset = get_preset("minimal")
    runtime = Runtime(PLUGIN_CATALOG, console=console)
    runtime.load_preset(preset)

    agent = Agent(
        model=OfflineModel(),
        session=runtime.services["session"],
        tools=runtime.tools,
        max_steps=4,
    )
    tui = ChatTUI(
        agent=agent,
        runtime=runtime,
        preset=preset,
        model_name="offline-mock（无需 API Key）",
        console=console,
    )
    tui.banner()
    agent.on_event = tui.on_event

    tui.handle_command("/tools")

    for question in QUESTIONS:
        console.print(f"\n[bold green]你 >[/bold green] {question}")
        answer = agent.run(question)
        console.print(
            Panel(
                Markdown(answer),
                title="[bold]dsh-mini[/bold]",
                border_style="green",
                padding=(0, 1),
            )
        )

    tui.handle_command("/plugins")
    runtime.dispose()

    svg = console.export_svg(title="dsh-mini · 实验三 · 插件式 agent TUI", clear=False)
    svg_path = OUT / "lab3-tui.svg"
    svg_path.write_text(svg, encoding="utf-8")

    # SVG 导出会给每段文字加 textLength，中文会被挤压重叠；截图走 HTML 导出，
    # 并把字体统一成 SimSun（ASCII 半角 / 汉字全角 = 1:2，正好对上终端单元格，
    # 框线字符也能连起来）。主题用 rich 自带的深色终端主题，贴近真实 TUI。
    text = console.export_text(clear=False)
    lines = len(text.splitlines())
    html = console.export_html(theme=SVG_EXPORT_THEME, clear=True, inline_styles=True)
    html = html.replace("</head>", _EXTRA_CSS + "</head>")
    html_path = OUT / "lab3-tui.html"
    html_path.write_text(html, encoding="utf-8")
    print(f"lines={lines}")
    return html_path


if __name__ == "__main__":
    print("saved ->", main())

"""实验四自检 / 演示：agent 循环真的会去调 web_search、web_fetch 和 web_images。

不需要 API Key：模型用 OfflineModel（规则触发工具），工具走真实网络，
所以能验证「L4 的插件接入 → 工具注册 → 模型决策 → 执行 → 回灌」整条链路。

    python scripts/demo_lab4.py                # 全部跑一遍
    python scripts/demo_lab4.py --offline-net  # 只看链路，不联网（预期报超时/失败文本）
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rich.console import Console  # noqa: E402

from dsh_mini.core.agent import Agent  # noqa: E402
from dsh_mini.core.llm import OfflineModel  # noqa: E402
from dsh_mini.core.plugin import Runtime  # noqa: E402
from dsh_mini.plugins import PLUGIN_CATALOG  # noqa: E402
from dsh_mini.presets import get_preset  # noqa: E402

QUESTIONS = [
    "帮我搜索一下 deepseek harness 是什么",
    "抓取 https://example.com 看看写了什么",
    "奶娃闪身步的 gif 给我个链接",
]


def main() -> int:
    console = Console(width=110)
    preset = get_preset("web")
    runtime = Runtime(PLUGIN_CATALOG, console=console)
    runtime.load_preset(preset)

    agent = Agent(
        model=OfflineModel(),
        session=runtime.services["session"],
        tools=runtime.tools,
        max_steps=4,
    )

    def on_event(event) -> None:
        if event.kind == "tool_call":
            console.print(f"[cyan]→ 调用 {event.data['name']}[/cyan] {event.data['arguments']}")
        elif event.kind == "tool_result":
            text = str(event.data["content"]).replace("\n", " ")[:160]
            console.print(f"[green]← {event.data['name']}[/green] {event.data['elapsed_ms']}ms: {text}…")
        elif event.kind == "error":
            console.print(f"[red]! {event.data['content']}[/red]")

    agent.on_event = on_event
    console.print(f"[bold]preset[/bold] = {preset.name}   [bold]工具[/bold] = {', '.join(runtime.tools.names())}")

    ok = True
    for question in QUESTIONS:
        console.rule(f"你 > {question}")
        try:
            answer = agent.run(question)
        except Exception as exc:  # noqa: BLE001 - 自检脚本，失败要能看到原因
            ok = False
            console.print(f"[red]本轮异常：{type(exc).__name__}: {exc}[/red]")
            continue
        failed = "失败" in answer or "模型调用失败" in answer
        ok = ok and not failed
        console.print(answer.strip()[:600])
        console.print()

    runtime.dispose()
    console.print("[bold green]链路自检通过[/bold green]" if ok else "[bold red]有工具调用失败，检查网络/参数[/bold red]")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

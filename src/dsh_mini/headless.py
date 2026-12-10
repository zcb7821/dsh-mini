"""无人值守入口：一个问题进，一段答案出。

给评测平台（harness-bench 等）当「可执行文件」用。这类平台不是让人点菜单，
而是把 agent 当子进程反复拉起，命令行长这样：

    run-agent.exe --baseurl https://bench.xxx/model/v1 --key <一次性 token> prompt "题目"

于是这里刻意 **不经过 typer / Click**：参数自己扫一遍，平台多传、少传、改大小写
都不会蹦出 ``No such option``；题目既可以从 ``prompt "…"`` 后面取，也可以从标准
输入读。约定：

- stdout：只输出最终答案（评测方打分的就这一行）；
- stderr：工具调用过程（``--trace``）与错误，随便看；
- 退出码：0 = 正常作答；2 = 根本没拿到题目。

模型通道优先用 ``--baseurl`` / ``--key``（平台发的临时通道，token 消耗才算在榜单上），
没给就回落到 ``.env`` 里的 ``DEEPSEEK_BASE_URL`` / ``DEEPSEEK_API_KEY``。
"""

from __future__ import annotations

import base64
import os
import sys
from typing import Any, Optional, Sequence

from rich.console import Console

from .core.agent import Agent
from .core.llm import DeepSeekModel, LLMError, OfflineModel
from .core.plugin import PluginError, Runtime
from .plugins import PLUGIN_CATALOG
from .presets import get_preset

__all__ = ["main", "parse_argv", "model_from_key"]


# 后面跟一个值的开关（统一转小写比较，兼容 --base-url / --baseurl 等写法）
_VALUE_FLAGS = {
    "--baseurl": "base_url",
    "--base-url": "base_url",
    "--base_url": "base_url",
    "--api-base": "base_url",
    "--key": "api_key",
    "--api-key": "api_key",
    "--api_key": "api_key",
    "--apikey": "api_key",
    "--token": "api_key",
    "--model": "model",
    "-m": "model",
    "--preset": "preset",
    "-p": "preset",
    "--max-steps": "max_steps",
    "--max_steps": "max_steps",
    "--timeout": "timeout",
}

# 后面紧跟题目的关键字（平台用的就是 prompt）
_QUESTION_FLAGS = {"prompt", "--prompt", "--question", "--task", "-q", "--query"}

# 不需要值的开关
_BOOL_FLAGS = {"--offline": "offline", "--trace": "trace"}


def model_from_key(key: Optional[str]) -> Optional[str]:
    """从平台发的一次性 token 里读出模型名。

    token 形如 ``model:run_xxx:ws-xxxx:223:1796871802:deepseek-v4.1-flash.<签名>``，
    前半段是 base64url。读不出来就返回 None，交给 ``DSH_MIN_MODEL`` 决定。
    """
    if not key:
        return None
    payload = key.split(".")[0]
    payload += "=" * (-len(payload) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload.encode("ascii")).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 - token 来自外部，格式坏了就当没有
        return None
    parts = [part for part in raw.split(":") if part]
    for part in reversed(parts):
        if any(tag in part for tag in ("deepseek", "gpt", "claude", "qwen", "glm", "kimi")):
            return part
    return None



def parse_argv(argv: Sequence[str]) -> dict[str, Any]:
    """把命令行扫成字典；认不出的开关记进 ``ignored`` 而不是报错。"""
    options: dict[str, Any] = {
        "question": "",
        "base_url": None,
        "api_key": None,
        "model": None,
        "preset": "web",
        "max_steps": 8,
        "timeout": None,
        "offline": False,
        "trace": False,
        "stdin": False,
        "ignored": [],
    }
    words: list[str] = []
    index = 0
    while index < len(argv):
        token = argv[index]
        lowered = token.lower()

        if token.startswith("-") and "=" in token:
            name, _, value = token.partition("=")
            mapped = _VALUE_FLAGS.get(name.lower())
            if mapped:
                options[mapped] = value
                index += 1
                continue

        if lowered in _BOOL_FLAGS:
            options[_BOOL_FLAGS[lowered]] = True
            index += 1
            continue

        if lowered in _QUESTION_FLAGS:
            index += 1
            collected: list[str] = []
            while index < len(argv) and not argv[index].startswith("-"):
                collected.append(argv[index])
                index += 1
            options["question"] = " ".join(collected)
            continue

        if lowered in _VALUE_FLAGS:
            mapped = _VALUE_FLAGS[lowered]
            if index + 1 < len(argv):
                options[mapped] = argv[index + 1]
                index += 2
            else:
                index += 1
            continue

        if token == "-":
            options["stdin"] = True
            index += 1
            continue

        if token.startswith("-") and len(token) > 1:
            options["ignored"].append(token)
            index += 1
            continue

        words.append(token)
        index += 1

    if not options["question"] and words:
        options["question"] = " ".join(words)
    return options


def _positive_int(value: Any, fallback: int) -> int:
    """把 ``--max-steps`` 之类的输入转成正整数，转不动就用默认值。"""
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return number if number > 0 else fallback


def main(argv: Optional[Sequence[str]] = None) -> int:
    """跑一轮：读题 → 装配 → 作答 → 打印。返回进程退出码。"""
    raw = list(sys.argv[1:] if argv is None else argv)
    options = parse_argv(raw)
    err = Console(stderr=True, width=110)

    from .cli import _load_env, _read_stdin_text  # 复用 .env 加载与编码兜底

    _load_env()

    question = str(options["question"]).strip()
    if not question:
        question = _read_stdin_text().strip()
    if not question:
        err.print("[red]没有拿到题目：既没有 prompt/位置参数，标准输入也是空的。[/red]")
        return 2

    try:
        preset = get_preset(str(options["preset"]))
    except ValueError as exc:
        err.print(f"[red]{exc}[/red]")
        return 2

    api_key = options["api_key"]
    base_url = options["base_url"]
    if api_key:
        os.environ["DEEPSEEK_API_KEY"] = str(api_key)
    if base_url:
        os.environ["DEEPSEEK_BASE_URL"] = str(base_url)

    llm: Any = None
    runtime = Runtime(PLUGIN_CATALOG, console=err)
    try:
        try:
            runtime.load_preset(preset)
        except PluginError as exc:
            err.print(f"[red]预设加载失败：{exc}[/red]")
            return 2

        if options["offline"]:
            llm = OfflineModel()
        else:
            try:
                llm = DeepSeekModel(
                    api_key=api_key,
                    base_url=base_url,
                    model=options["model"] or model_from_key(api_key),
                    timeout=float(options["timeout"] or 90.0),
                )
            except (LLMError, ValueError) as exc:
                err.print(f"[red]{exc}[/red]")
                return 2

        if options["trace"]:
            err.print(
                f"[dim]preset={preset.name} model={getattr(llm, 'name', '?')} "
                f"题目={question[:80]}[/dim]"
            )

        agent = Agent(
            model=llm,
            session=runtime.services["session"],
            tools=runtime.tools,
            max_steps=_positive_int(options["max_steps"], 8),
        )
        if options["trace"]:

            def on_event(event) -> None:
                if event.kind == "tool_call":
                    err.print(f"[cyan]→ {event.data['name']}[/cyan] {event.data['arguments']}")
                elif event.kind == "tool_result":
                    detail = str(event.data["content"]).replace("\n", " ")[:200]
                    err.print(f"[green]← {event.data['name']}[/green] {event.data['elapsed_ms']}ms {detail}")

            agent.on_event = on_event

        try:
            answer = agent.run(question)
        except Exception as exc:  # noqa: BLE001 - 评测方只看 stdout，异常也要给出答案
            err.print(f"[red]作答失败：{type(exc).__name__}: {exc}[/red]")
            answer = f"（本轮没有拿到答案：{type(exc).__name__}）"

        text = (answer or "").strip() or "（模型没有给出内容）"
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
        return 0
    finally:
        runtime.dispose()
        close = getattr(llm, "close", None)
        if callable(close):
            close()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


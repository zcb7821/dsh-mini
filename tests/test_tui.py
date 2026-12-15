"""交互窗口输入层的回归测试：退格键失效 / 闪退问题。"""
from __future__ import annotations

import builtins
import io

import pytest
from rich.console import Console

import dsh_mini.tui as tui_module
from dsh_mini.tui import ChatTUI


def _make_tui() -> ChatTUI:
    from unittest.mock import MagicMock

    agent = MagicMock()
    runtime = MagicMock()
    runtime.tools.names.return_value = []
    runtime.loaded.return_value = []
    preset = MagicMock()
    preset.name = "web"
    console = Console(file=io.StringIO(), force_terminal=False)
    return ChatTUI(agent=agent, runtime=runtime, preset=preset, console=console)


def test_simple_input_env_uses_builtin_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """DSH_SIMPLE_INPUT=1 时绕过 prompt_toolkit，用系统原生 input()。"""
    monkeypatch.setenv("DSH_SIMPLE_INPUT", "1")
    calls = {"input": 0, "pt": 0}

    def fake_prompt_session(*args, **kwargs):  # pragma: no cover - 不该被调用
        calls["pt"] += 1
        raise AssertionError("兼容模式下不应构造 PromptSession")

    def fake_input(prompt: str = "") -> str:
        calls["input"] += 1
        return "你好"

    monkeypatch.setattr(tui_module, "PromptSession", fake_prompt_session)
    monkeypatch.setattr(builtins, "input", fake_input)

    ask = _make_tui()._make_ask()
    assert ask() == "你好"
    assert calls["pt"] == 0
    assert calls["input"] == 1


def test_prompt_exception_falls_back_without_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """prompt_toolkit 抛异常时切到 input() 继续，不再让窗口闪退。"""
    monkeypatch.delenv("DSH_SIMPLE_INPUT", raising=False)
    t = _make_tui()

    raised = {"done": False}

    def bad_ask() -> str:
        if not raised["done"]:
            raised["done"] = True
            raise RuntimeError("dirty terminal")
        return "/exit"

    monkeypatch.setattr(t, "_make_ask", lambda: bad_ask)
    monkeypatch.setattr(builtins, "input", lambda prompt="": "/exit")

    # 不应向外抛异常：异常被捕获后退化到 input()，随后 /exit 正常退出
    t.run()
    assert raised["done"]

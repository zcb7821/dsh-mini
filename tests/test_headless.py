"""``dsh_mini.headless`` 的用例：评测平台那套命令行必须能原样吃下。

harness-bench 这类平台不是人，它把 agent 当子进程拉起来，命令行长这样：

    run-agent.exe --baseurl https://bench.xxx/model/v1 --key <token> prompt "题目"

这里锁住三件事：参数怎么解析、token 里的模型名怎么读、stdout 是否只有答案。
"""

from __future__ import annotations

import base64
import io
import sys

import pytest

from dsh_mini import headless


def _token(payload: str) -> str:
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=") + ".sig"


def test_parse_benchmark_style_argv():
    options = headless.parse_argv(
        ["--baseurl", "https://bench.ainami.tech:3071/model/v1", "--key", "abc", "prompt", "牛来是什么梗"]
    )

    assert options["base_url"] == "https://bench.ainami.tech:3071/model/v1"
    assert options["api_key"] == "abc"
    assert options["question"] == "牛来是什么梗"
    assert options["ignored"] == []


def test_parse_keeps_flags_after_prompt():
    """run-agent.cmd 会在 %* 后面追自己的开关，不能把它们算进题目。"""
    options = headless.parse_argv(["prompt", "问题", "-p", "minimal", "--trace"])

    assert options["question"] == "问题"
    assert options["preset"] == "minimal"
    assert options["trace"] is True


def test_parse_accepts_equals_form_and_ignores_unknown_flags():
    options = headless.parse_argv(["--base-url=https://x/v1", "--api-key=kk", "--judge-run-id=7", "你好"])

    assert options["base_url"] == "https://x/v1"
    assert options["api_key"] == "kk"
    assert options["question"] == "你好"
    assert options["ignored"] == ["--judge-run-id=7"]


def test_parse_joins_bare_words():
    options = headless.parse_argv(["喝大水", "练薄肌", "睡大觉"])

    assert options["question"] == "喝大水 练薄肌 睡大觉"


def test_model_from_key_reads_model_name():
    token = _token("model:run_abc:ws-773B4C:223:1796871802:deepseek-v4.1-flash")

    assert headless.model_from_key(token) == "deepseek-v4.1-flash"


def test_model_from_key_tolerates_garbage():
    assert headless.model_from_key("not-a-token") is None
    assert headless.model_from_key(None) is None


def test_main_prints_only_answer_for_benchmark_argv(capsys):
    code = headless.main(["--baseurl", "https://x.invalid/v1", "--key", "abc", "prompt", "你好", "-p", "minimal", "--offline"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip()
    assert "离线" in captured.out or "演示" in captured.out


def test_main_reads_question_from_stdin(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO("你好".encode("utf-8")), encoding="utf-8"))

    code = headless.main(["-p", "minimal", "--offline"])

    assert code == 0
    assert capsys.readouterr().out.strip()


def test_main_without_question_exits_with_2(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b""), encoding="utf-8"))

    assert headless.main(["-p", "minimal", "--offline"]) == 2
    assert capsys.readouterr().out == ""


def test_main_reports_bad_preset(capsys):
    assert headless.main(["问题", "-p", "nope", "--offline"]) == 2


@pytest.mark.parametrize("raw", ["8", "0", "abc", None])
def test_positive_int_falls_back(raw):
    assert headless._positive_int(raw, 8) == 8


def test_positive_int_keeps_valid_value():
    assert headless._positive_int("3", 8) == 3

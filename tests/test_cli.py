"""CLI 入口的小用例：``call`` 的参数来源（标准输入 / ``@文件``）与编码兜底。

Windows 上最容易踩的两个坑都收在这里：

- PowerShell 会吞掉命令行里的双引号 → 用 ``-`` 从标准输入读；
- 标准输入走的是控制台代码页（简体中文 GBK），不是 UTF-8 → 需要编码兜底。
"""

from __future__ import annotations

import io
import sys

from typer.testing import CliRunner

from dsh_mini import cli


def test_read_stdin_text_falls_back_to_gbk(monkeypatch):
    payload = '{"query": "闪身步"}'.encode("gbk")
    stream = io.TextIOWrapper(io.BytesIO(payload), encoding="cp936")
    monkeypatch.setattr(sys, "stdin", stream)

    text = cli._read_stdin_text()

    assert "闪身步" in text


def test_read_stdin_text_prefers_utf8(monkeypatch):
    payload = '{"query": "梗图"}'.encode("utf-8-sig")
    stream = io.TextIOWrapper(io.BytesIO(payload), encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", stream)

    assert cli._read_stdin_text() == '{"query": "梗图"}'


def test_call_reads_arguments_from_json_file(tmp_path):
    args = tmp_path / "args.json"
    args.write_text('{"text": "从文件读参数"}', encoding="utf-8")

    result = CliRunner().invoke(cli.app, ["call", "echo", f"@{args}", "-p", "minimal"])

    assert result.exit_code == 0, result.output
    assert "从文件读参数" in result.output


def test_ask_prints_answer_from_argument():
    """``ask`` 是被评测平台当「考生」调用的入口：stdout 只该有答案。"""
    result = CliRunner().invoke(cli.app, ["ask", "你好", "-p", "minimal", "--offline"])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip()


def test_ask_reads_question_from_stdin():
    result = CliRunner().invoke(
        cli.app, ["ask", "-", "-p", "minimal", "--offline"], input="你好"
    )

    assert result.exit_code == 0, result.output
    assert result.stdout.strip()


def test_ask_empty_question_exits_with_2():
    result = CliRunner().invoke(cli.app, ["ask", "-", "-p", "minimal", "--offline"], input="")

    assert result.exit_code == 2


def test_call_missing_json_file_reports_error(tmp_path):
    missing = tmp_path / "nope.json"

    result = CliRunner().invoke(cli.app, ["call", "echo", f"@{missing}", "-p", "minimal"])

    assert result.exit_code == 1
    assert "参数文件不存在" in result.output

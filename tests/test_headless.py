"""``dsh_mini.headless`` 的用例：评测平台那套命令行必须能原样吃下。

harness-bench 这类平台不是人，它把 agent 当子进程拉起来，命令行长这样：

    run-agent.exe --baseurl https://bench.xxx/model/v1 --key <token> prompt "题目"

这里锁住四件事：参数怎么解析、token 里的模型名怎么读、stdout 的结果块长得对不对、
轨迹文件是否满足平台那套严格校验。
"""

from __future__ import annotations

import base64
import io
import json
import sys
from pathlib import Path

import pytest

from dsh_mini import headless
from dsh_mini.core.session import Session

#: 平台只认这些字段，多一个都会判 output_error
TRACE_FIELDS = {"seq", "turn", "time", "role", "content", "name", "arguments", "result"}


def _token(payload: str) -> str:
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=") + ".sig"


def _parse_block(stdout: str) -> dict:
    start = stdout.index("<hb_result>") + len("<hb_result>")
    end = stdout.index("</hb_result>")
    return json.loads(stdout[start:end])


def _records(trace_path: str) -> list[dict]:
    return [json.loads(line) for line in Path(trace_path).read_text(encoding="utf-8").splitlines()]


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


def test_model_from_key_reads_preflight_key():
    """预检 key 带 pf_ 头，不剥离会解出乱码、回退到错误模型名。"""
    raw = base64.urlsafe_b64encode(
        b"preflight:W7DK33EMCFWPAMWX2P4Y4FPSRD:image-001:481:1797469389:deepseek-v4.1-flash"
    ).decode("ascii").rstrip("=")
    token = "pf_" + raw + ".sig"

    assert headless.model_from_key(token) == "deepseek-v4.1-flash"
    assert headless._is_preflight_key(token) is True


def test_formal_key_is_not_preflight_even_with_simple_question():
    """正式题 key 加「你好」这种题面，也绝不能走预检快速通道。"""
    token = _token("model:run_abc:ws-773B4C:223:1796871802:deepseek-v4.1-flash")

    assert headless._is_preflight_key(token) is False
    assert headless._is_formal_platform_key(token) is True


def test_build_trace_keeps_standalone_tool_records():
    """新核心直接执行工具，没有 assistant.tool_calls；证据也必须写进 trace。"""
    session = Session(system_prompt="")
    session.add_user("查一下答案")
    session.add_assistant(
        "",
        [{"id": "search_0", "type": "function",
          "function": {"name": "web_search", "arguments": "{}"}}],
    )
    session.add_tool("search_0", "搜索后端: test，命中 3 条 URL")

    records = headless.build_trace(session, answer="42")

    assert any(r.get("role") == "tool" and r.get("name") == "web_search"
               and "命中 3 条" in r.get("result", "") for r in records)


def test_main_prints_only_answer_for_benchmark_argv(capsys):
    code = headless.main(["--baseurl", "https://x.invalid/v1", "--key", "abc", "prompt", "你好", "-p", "minimal", "--offline"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip()
    assert "离线" in captured.out or "演示" in captured.out


def test_main_prints_result_block_with_answer_outputs_and_trace(capsys, tmp_path, monkeypatch):
    """平台要的是 ``<hb_result>{answer,outputs,trace}</hb_result>``，不是裸答案。"""
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))

    code = headless.main(["prompt", "你好", "-p", "minimal", "--offline"])

    assert code == 0
    result = _parse_block(capsys.readouterr().out)
    assert set(result) == {"answer", "outputs", "trace"}
    assert result["answer"].strip()
    assert result["outputs"] == []

    trace = Path(result["trace"])
    assert trace.is_absolute() and trace.name == "trace.jsonl" and trace.exists()
    assert trace.parent == tmp_path

    records = _records(result["trace"])
    assert [record["seq"] for record in records] == list(range(len(records)))
    assert {record["role"] for record in records} <= {"system", "user", "assistant", "tool"}
    assert any(record["role"] == "user" for record in records)
    assert records[-1]["role"] == "assistant" and records[-1]["content"]
    assert all(set(record) <= TRACE_FIELDS for record in records)


def test_main_plain_flag_prints_only_answer(capsys, monkeypatch):
    """人用的场景（``dsh-mini ask``）加 --plain，stdout 就只剩答案。"""
    monkeypatch.setenv("DSH_AGENT_CWD", str(Path.cwd()))

    code = headless.main(["prompt", "你好", "-p", "minimal", "--offline", "--plain"])

    out = capsys.readouterr().out
    assert code == 0
    assert "<hb_result>" not in out
    assert out.strip()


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


def test_build_trace_records_tool_call_and_strips_signed_links():
    session = Session(system_prompt="系统提示")
    session.add_user("看图 ![附件 1](https://bench.example/assets/a.png?ticket=TICKET123) 再回答")
    session.add_assistant(
        "",
        [{"id": "call_1", "type": "function", "function": {"name": "web_search", "arguments": '{"query": "牛来"}'}}],
    )
    session.add_tool("call_1", "搜索后端: baidu-mobile，共 5 条结果")

    records = headless.build_trace(session, answer="牛来是电影梗")

    assert [record["seq"] for record in records] == [0, 1, 2, 3]
    assert [record["role"] for record in records] == ["system", "user", "tool", "assistant"]
    assert records[0]["turn"] == 0 and records[1]["turn"] == 1  # 首轮前的系统提示用 0
    assert records[1]["content"] == "看图 [附件 1] 再回答"  # 带签名的链接被抹掉
    assert records[2]["name"] == "web_search"
    assert records[2]["arguments"] == {"query": "牛来"}
    assert "baidu-mobile" in records[2]["result"]
    assert records[3]["content"] == "牛来是电影梗"  # 最终答案补一条 assistant
    assert all(set(record) <= TRACE_FIELDS for record in records)
    assert "ticket" not in json.dumps(records, ensure_ascii=False)


def test_build_trace_scrubs_one_time_token():
    session = Session(system_prompt="")
    session.add_user("token 是 abc.def 的题")

    records = headless.build_trace(session, secret="abc.def")

    assert records[0]["content"] == "token 是 *** 的题"


def test_build_trace_falls_back_to_question_and_answer():
    """会话里什么都没有（模型没跑起来）也得凑出 user + assistant 两条。"""
    session = Session(system_prompt="")

    records = headless.build_trace(session, question="问题", answer="答案")

    assert [record["role"] for record in records] == ["user", "assistant"]
    assert records[0]["content"] == "问题" and records[1]["content"] == "答案"
    assert [record["seq"] for record in records] == [0, 1]


def test_write_trace_returns_absolute_path(tmp_path):
    session = Session(system_prompt="")
    session.add_user("你好")

    path = headless.write_trace(session, answer="你好", directory=tmp_path)

    assert Path(path).is_absolute()
    assert Path(path).parent == tmp_path
    assert _records(path)[0]["role"] == "user"


def test_dump_result_writes_question_answer_and_trace(tmp_path, monkeypatch):
    """``DSH_AGENT_DUMP`` 打开时把题面 / 答案 / 轨迹留一份（attempt 目录会被删）。"""
    from dsh_mini.core.session import Session as _Session

    monkeypatch.setenv("DSH_AGENT_DUMP", str(tmp_path / "dump"))
    monkeypatch.setenv("DSH_AGENT_CWD", str(tmp_path))
    session = _Session(system_prompt="")
    session.add_user("看图 ![附件 1](https://bench.example/a.png?ticket=SECRET) 再答")

    trace_path = headless.write_trace(session, answer="答案", directory=tmp_path)
    dumped = headless.dump_result("看图 ![附件 1](https://bench.example/a.png?ticket=SECRET) 再答", "答案", trace_path, secret="k-1")

    assert dumped is not None and dumped.exists()
    payload = json.loads(dumped.read_text(encoding="utf-8"))
    assert payload["answer"] == "答案"
    assert "[附件 1]" in payload["question"] and "SECRET" not in payload["question"]
    assert payload["trace_jsonl"].strip().startswith("{")


def test_dump_result_is_off_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("DSH_AGENT_DUMP", raising=False)

    assert headless.dump_result("问题", "答案", "") is None


def test_format_result_has_exactly_three_fields():
    block = headless.format_result("答案", "C:\\work\\trace.jsonl")

    assert block.startswith("<hb_result>") and block.endswith("</hb_result>")
    assert json.loads(block.split("\n")[1]) == {
        "answer": "答案",
        "outputs": [],
        "trace": "C:\\work\\trace.jsonl",
    }


@pytest.mark.parametrize("raw", ["8", "0", "abc", None])
def test_positive_int_falls_back(raw):
    assert headless._positive_int(raw, 8) == 8

def test_positive_int_keeps_valid_value():
    assert headless._positive_int("3", 8) == 3


def test_positive_float_reads_budget_seconds():
    assert headless._positive_float("140", 150.0) == 140.0
    assert headless._positive_float("abc", 150.0) == 150.0


@pytest.mark.parametrize("raw", ["0", 0, "", None])
def test_positive_float_zero_or_empty_means_unlimited(raw):
    assert headless._positive_float(raw, 150.0) is None


def test_parse_benchmark_style_argv_defaults():
    """平台只传 baseurl/key/prompt，其余用默认值：步数 12、循环预算 35 秒。

    35 秒是「工具循环」预算，不含附件读图与收尾模型调用；两者加上去才对齐
    平台预检 60 秒的硬窗口（正式题限时 180 秒，余量充足）。
    """
    options = headless.parse_argv(["--baseurl", "https://x/v1", "--key", "k", "prompt", "问题"])

    assert options["max_steps"] == 12
    assert options["budget"] == 35.0


def test_parse_accepts_budget_flag():
    options = headless.parse_argv(["--budget", "120", "prompt", "问题"])

    assert options["budget"] == "120"

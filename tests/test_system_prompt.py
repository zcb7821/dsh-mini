"""系统提示词的硬约束：榜单判官按答案判分，答案写太长反而吃亏。"""

from __future__ import annotations

from dsh_mini.core.system_prompt import DEFAULT_SYSTEM_PROMPT, build_system_prompt


def test_default_prompt_caps_answer_length():
    """题面常写「请简短回答」，提示词里必须把「150 字 / 最多 2 条链接」写成明文。"""
    assert "150 字" in DEFAULT_SYSTEM_PROMPT
    assert "来源链接最多留 2 条" in DEFAULT_SYSTEM_PROMPT
    assert "请简短回答" in DEFAULT_SYSTEM_PROMPT


def test_default_prompt_forbids_dumping_tool_output():
    """把检索日志整段贴回去既烧 Token，也容易被判成答非所问。"""
    assert "不要复述检索过程" in DEFAULT_SYSTEM_PROMPT
    assert "不要把搜索结果整段照抄" in DEFAULT_SYSTEM_PROMPT


def test_build_system_prompt_appends_tool_list():
    prompt = build_system_prompt(["web_search", "web_fetch"])

    assert prompt.startswith(DEFAULT_SYSTEM_PROMPT)
    assert "当前可调用工具：web_search、web_fetch" in prompt


def test_build_system_prompt_without_tools_is_unchanged():
    assert build_system_prompt() == DEFAULT_SYSTEM_PROMPT
    assert build_system_prompt([]) == DEFAULT_SYSTEM_PROMPT

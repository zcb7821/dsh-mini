"""系统提示词的硬约束：榜单判官按答案判分，答案写太长反而吃亏。"""

from __future__ import annotations

from pathlib import Path

from dsh_mini.core.system_prompt import DEFAULT_SYSTEM_PROMPT, build_system_prompt

#: 往期出现过的题目实体 / 答案，只作为回归守卫使用，绝不允许写进生产代码或提示词。
QUESTION_SPECIFIC_MARKERS = (
    "北京中轴线", "世界遗产", "UNESCO", "考工记", "周礼", "赵泠", "MiniMax",
    "上市开支", "1714", "2024年7月27日", "20421", "20,421", "15422", "15,422",
    "1969-04-10", "9114", "6,402,086", "18136", "332",
)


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


def test_prompt_never_contains_question_specific_answers():
    """提示词只放通用规则；题目事实 / 答案必须来自运行时的 user / tool 消息。"""
    prompt = build_system_prompt(["web_search", "web_fetch", "web_images", "page_images"])
    leaked = [marker for marker in QUESTION_SPECIFIC_MARKERS if marker in prompt]
    assert not leaked, f"system prompt 写入了题目专属内容: {leaked}"


def test_production_code_never_contains_question_specific_answers():
    """连注释和工具描述也不写题目答案，避免被当成对着题目写死。"""
    root = Path(__file__).resolve().parents[1] / "src" / "dsh_mini"
    leaked: list[str] = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for marker in QUESTION_SPECIFIC_MARKERS:
            if marker in text:
                leaked.append(f"{path.relative_to(root).as_posix()}: {marker}")
    assert not leaked, "生产代码里出现了题目专属内容: " + "; ".join(leaked)


def test_prompt_teaches_multi_hop_and_no_fabrication():
    """溯源题要先搜出人名再搜属性；精确数字不能编；别用「未查证」逃避。"""
    assert "多跳查询" in DEFAULT_SYSTEM_PROMPT
    assert "分两步" in DEFAULT_SYSTEM_PROMPT
    assert "绝对不能凭印象估算或编造" in DEFAULT_SYSTEM_PROMPT
    assert "不要因为「可能不准」就用「未查证」逃避作答" in DEFAULT_SYSTEM_PROMPT


def test_prompt_forbids_skipping_explicitly_requested_tools():
    """题面明文要求先检索 / 抓取时，不许因附件读不到就跳过工具直接拒答。"""
    assert "题面明文要求工具" in DEFAULT_SYSTEM_PROMPT
    assert "必须真的先调用对应工具" in DEFAULT_SYSTEM_PROMPT
    assert "这类回答必然不得分" in DEFAULT_SYSTEM_PROMPT


def test_prompt_forbids_image_tools_for_text_facts():
    """问文字事实（年份/编号/名称）时禁止用找图工具，即使题面提到索引图。"""
    assert "答案本身就是图" in DEFAULT_SYSTEM_PROMPT
    assert "绝不要调 page_images" in DEFAULT_SYSTEM_PROMPT
    assert "web_search + web_fetch" in DEFAULT_SYSTEM_PROMPT

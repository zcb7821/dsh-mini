"""离线演示模型（OfflineModel）的规则测试：不联网、不需要 API Key。"""

from __future__ import annotations

import json

from dsh_mini.core.llm import OfflineModel


def tool_schema(*names: str) -> list[dict]:
    return [{"type": "function", "function": {"name": name, "parameters": {}}} for name in names]


def test_offline_model_extracts_keywords_before_searching():
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "帮我搜索一下 deepseek harness 是什么"}],
        tools=tool_schema("web_search"),
    )

    assert response.tool_calls[0].name == "web_search"
    # 「帮我搜索一下」「是什么」这些壳要被去掉，只留关键词
    assert json.loads(response.tool_calls[0].arguments)["query"] == "deepseek harness"


def test_offline_model_prefers_web_fetch_when_url_given():
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "抓取 https://example.com 看看写了什么"}],
        tools=tool_schema("web_search", "web_fetch"),
    )

    call = response.tool_calls[0]
    assert call.name == "web_fetch"
    assert json.loads(call.arguments)["url"] == "https://example.com"


def test_offline_model_summarizes_tool_results_without_looping():
    model = OfflineModel()

    response = model.chat(
        [
            {"role": "user", "content": "帮我搜索 dsh"},
            {"role": "assistant", "content": "我先联网搜索一下。"},
            {"role": "tool", "content": "搜索后端: bing，共 1 条结果\n1. dsh 文档"},
        ],
        tools=tool_schema("web_search"),
    )

    assert response.tool_calls == []
    assert "dsh 文档" in response.content
    assert "离线演示模式" in response.content


def test_offline_model_explains_when_no_tool_matches():
    model = OfflineModel()

    response = model.chat([{"role": "user", "content": "你好"}], tools=tool_schema("web_search"))

    assert response.tool_calls == []
    assert "DEEPSEEK_API_KEY" in response.content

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


def test_offline_model_prefers_web_images_for_image_requests():
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "搜索一下科比冰红茶梗图"}],
        tools=tool_schema("web_search", "web_images"),
    )

    call = response.tool_calls[0]
    # 「梗图」这种要图的说法优先走图片检索，而不是网页搜索
    assert call.name == "web_images"
    assert "冰红茶" in json.loads(call.arguments)["query"]


def test_offline_model_falls_back_to_search_without_web_images():
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "搜索一下科比冰红茶梗图"}],
        tools=tool_schema("web_search"),
    )

    assert response.tool_calls[0].name == "web_search"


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


def test_offline_model_searches_for_meme_questions():
    """「牛来是啥原因急得喊妈妈？」以前会被判成"不需要工具"，现在必须去搜。"""
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "牛来是啥原因急得喊妈妈？"}],
        tools=tool_schema("web_search", "web_images"),
    )

    call = response.tool_calls[0]
    assert call.name == "web_search"
    query = json.loads(call.arguments)["query"]
    assert query.startswith("牛来")
    assert "梗" in query  # 梗表补了「梗 / 出处」这类上下文词


def test_offline_model_searches_for_plain_question_without_search_words():
    """没有「搜索 / 最新」字样的疑问句也要触发检索（准确率这类事实问题）。"""
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "qwen3 1.7B 模型在 gsm8k 的准确率是多少？"}],
        tools=tool_schema("web_search"),
    )

    assert response.tool_calls[0].name == "web_search"
    assert "gsm8k" in json.loads(response.tool_calls[0].arguments)["query"]


def test_offline_model_adds_official_word_for_fact_checks():
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "中国 11 月制造业 PMI 回升至 78% 这个消息对吗？"}],
        tools=tool_schema("web_search"),
    )

    query = json.loads(response.tool_calls[0].arguments)["query"]
    assert "PMI" in query
    assert "78%" in query  # 要核对的关键数字不能丢
    assert query.endswith("官方")


def test_offline_model_uses_web_images_for_visual_meme():
    """「梁文锋网络形象的图片」要补上「肌肉猛男 二创」，否则搜不到那张图。"""
    model = OfflineModel()

    response = model.chat(
        [{"role": "user", "content": "给我一个梁文锋网络形象的图片链接"}],
        tools=tool_schema("web_search", "web_images"),
    )

    call = response.tool_calls[0]
    assert call.name == "web_images"
    query = json.loads(call.arguments)["query"]
    assert "梁文锋" in query
    assert "肌肉猛男" in query


def test_offline_model_answers_capability_question_instead_of_searching():
    model = OfflineModel()

    for text in ("serper api", "message 和 trace 输出到 log"):
        response = model.chat([{"role": "user", "content": text}], tools=tool_schema("web_search"))
        assert response.tool_calls == [], text
        assert "离线演示模式" not in response.content


def test_offline_model_summary_picks_the_most_relevant_hit():
    """搜索结果第一条不一定是答案：摘要要挑跟问题最贴近的那条先讲。"""
    model = OfflineModel()
    body = (
        "搜索后端: so360，共 2 条结果\n"
        "1. 牛来电影购票入口\n   https://example.com/ticket\n   影院购票\n"
        "2. 牛来喊妈妈是什么梗\n   https://example.com/meme\n   电影《牛来》片段走红后形成热梗"
    )

    response = model.chat(
        [
            {"role": "user", "content": "牛来是啥原因急得喊妈妈？"},
            {"role": "assistant", "content": "我先联网查一下。"},
            {"role": "tool", "content": body},
        ],
        tools=tool_schema("web_search"),
    )

    assert "最贴近问题的是：《牛来喊妈妈是什么梗》" in response.content
    assert "电影《牛来》片段走红后形成热梗" in response.content


def test_offline_model_summary_skips_aggregator_pages():
    """「XX 短视频大全」这类页标题照抄检索词，重合率最高但没信息量，要跳过。"""
    model = OfflineModel()
    body = (
        "搜索后端: so360，共 2 条结果\n"
        "1. 牛来 急得喊妈妈 梗 电影 出处-短视频大全\n"
        "   https://tv.360kan.com/s?q=牛来\n   出处&src=mohe-short_video\n"
        "2. 包贝尔复制《牛来》喊妈妈名场面引传播\n"
        "   https://weibo.com/2/detail/5333150007821622\n"
        "   2026年8月28日 - 《牛来》从冷门小动画一路靠网友玩梗逆袭"
    )

    response = model.chat(
        [
            {"role": "user", "content": "牛来是啥原因急得喊妈妈？"},
            {"role": "assistant", "content": "我先联网查一下。"},
            {"role": "tool", "content": body},
        ],
        tools=tool_schema("web_search"),
    )

    assert "《包贝尔复制《牛来》喊妈妈名场面引传播》" in response.content
    assert "短视频大全" not in response.content.split("工具返回结果如下：")[0]


def test_offline_model_retries_search_when_results_look_off_topic():
    """360 偶尔被限流、Bing 回了「牛」的词条 →「重合度 0%」时换梗表关键词重搜一次。"""
    model = OfflineModel()

    response = model.chat(
        [
            {"role": "user", "content": "牛来是啥原因急得喊妈妈？"},
            {"role": "assistant", "content": "我先联网查一下。"},
            {
                "role": "tool",
                "content": "搜索后端: bing，共 1 条结果\n注意: 这些结果和查询词的重合度只有 0%\n1. 牛（汉语文字）_百度百科",
            },
        ],
        tools=tool_schema("web_search"),
    )

    assert response.tool_calls[0].name == "web_search"
    query = json.loads(response.tool_calls[0].arguments)["query"]
    assert "牛来" in query and "梗" in query


def test_offline_model_retries_only_once_then_answers():
    """重搜一次后仍不相关，就要老实收尾，不能无限打搜索。"""
    model = OfflineModel()
    messages = [
        {"role": "user", "content": "牛来是啥原因急得喊妈妈？"},
        {"role": "assistant", "content": "我先联网查一下。"},
        {"role": "tool", "content": "搜索后端: bing，共 1 条结果\n注意: 重合度只有 0%\n1. 牛（汉语文字）"},
        {"role": "assistant", "content": "我换个关键词再搜一次。"},
        {"role": "tool", "content": "搜索后端: bing，共 1 条结果\n注意: 重合度只有 0%\n1. 牛科"},
    ]

    response = model.chat(messages, tools=tool_schema("web_search"))

    assert response.tool_calls == []
    assert "离线演示模式" in response.content


def test_offline_model_summary_includes_meme_background():
    model = OfflineModel()

    response = model.chat(
        [
            {"role": "user", "content": "咕咕嘎嘎是那个角色？"},
            {"role": "assistant", "content": "我先联网查一下。"},
            {"role": "tool", "content": "搜索后端: so360，共 1 条结果\n1. 咕咕嘎嘎是什么梗"},
        ],
        tools=tool_schema("web_search"),
    )

    assert "梗表" in response.content
    assert "咕咕嘎嘎" in response.content
    assert "搜索后端: so360" in response.content

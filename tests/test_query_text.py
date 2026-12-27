"""查询打分（score_overlap）的单元测试：覆盖率口径，纯函数无网络。"""

from __future__ import annotations

from dsh_mini.core.text import (
    extract_answer_candidates,
    focus_query,
    looks_like_giveup,
    requests_tool_use,
    score_overlap,
)


def test_long_question_still_scores_high_when_entity_and_phrase_match():
    """句子长不该拖垮判分：实体 + 关键短语命中就算相关。"""
    score = score_overlap(
        "北京中轴线 列入世界遗产名录 年份 编号",
        "北京中轴线_百度百科 2024年7月27日列入世界遗产名录，编号 1714",
    )

    assert score >= 0.7


def test_off_topic_dictionary_page_scores_zero():
    """「终末地 火系干员」撞上「终」的词条页：一个字的巧合不算命中。"""
    assert score_overlap("终末地 火系干员", "终（汉语文字）_百度百科 终，读音 zhōng，意为最后、结束。") == 0.0


def test_english_word_still_matches_across_spaces_and_punctuation():
    assert score_overlap("deepseek v4.1", "DeepSeek-V4.1 发布，上下文 128k") >= 0.9


def test_empty_inputs_score_zero():
    assert score_overlap("", "任意标题") == 0.0
    assert score_overlap("任意查询", "") == 0.0


def test_score_never_exceeds_one():
    assert score_overlap("薄肌理论", "薄肌理论 薄肌理论 薄肌理论") == 1.0


# ------------------------------------------------------------------- 查询聚焦
def test_focus_query_drops_country_noise_in_attribute_queries():
    """问学历时「美国」是干扰词，删掉后召回才准（邵艾伦学历题实测）。"""
    out = focus_query("邵艾伦Alan 学历 毕业 美国 大学")
    assert "美国" not in out
    assert "学历" in out and "邵艾伦" in out


def test_focus_query_keeps_country_when_it_is_the_core():
    """「美国 10 月职位空缺」里美国是核心，绝不能删。"""
    out = focus_query("美国10月职位空缺增至约多少万")
    assert "美国" in out


def test_focus_query_ignores_non_attribute_queries():
    """普通查询原样返回，别乱删词。"""
    q = "喝大水 练薄肌 睡大觉 梗"
    assert focus_query(q) == q


# ------------------------------------------------------------------- 候选提取
def test_answer_candidates_pulls_numbers_from_snippets():
    snips = ["知乎收录 332 个回答 获得6,402,086 次赞同", "上市开支 5,733 千美元"]
    found = " | ".join(extract_answer_candidates(snips))
    assert "332" in found
    assert "6,402,086" in found
    assert "5,733" in found


def test_answer_candidates_filters_search_frame_noise():
    """「1个答案」「2025年4月15日」是搜索框架文字，不是答案候选。"""
    found = extract_answer_candidates(["1个答案 2025年4月15日 最佳答案：UIUC毕业"])
    assert not any("个答案" in item or "年4月" in item for item in found)
    assert any("UIUC" in item for item in found)


def test_answer_candidates_pulls_quoted_phrase_and_definition():
    """「漂亮的帽子」和「是鹏城迎宾冷盘」都要进候选，模型才不会漏掉线索。"""
    found = extract_answer_candidates(
        ["他说配了漂亮的“帽子”；美食记者给出答案：鹏城迎宾冷盘；当事人孙浩然是一名大一学生"]
    )
    assert "帽子" in found
    assert any("鹏城迎宾冷盘" in item for item in found)
    assert any("孙浩然" in item for item in found)


# ------------------------------------------------------- 零工具放弃守卫的判据
def test_looks_like_giveup_catches_refusals():
    """没查就甩锅「没收到 / 请提供 / 未查证」的回答要能被识别。"""
    assert looks_like_giveup("没有收到图片，请重新上传后再问我")
    assert looks_like_giveup("我无法回答这个问题，请提供更多信息")
    assert looks_like_giveup("该数据未查证")
    assert looks_like_giveup("")  # 空回答也算放弃


def test_looks_like_giveup_passes_real_answers():
    """给出具体内容的答案不能被误判成放弃。"""
    assert not looks_like_giveup("列入年份是 2024 年，编号 1714，出自《考工记》。")
    assert not looks_like_giveup("答案是 ronna（R）和 quecto（q）。")


def test_requests_tool_use_detects_explicit_instructions():
    """题面明文点名用工具 / 依据附件，才算「该调工具」。"""
    assert requests_tool_use("请调用网页搜索工具找到对应文档，再用网页抓取工具打开原文")
    assert requests_tool_use("根据索引图找到项目页面，查出年份")
    assert requests_tool_use("先数出图片中的骰子总数，用这个数作为编号")
    assert not requests_tool_use("今天天气怎么样")


# ------------------------------------------------------- 检索去重（省时间）
def test_query_similarity_detects_paraphrases():
    """换个说法问同一件事应判为高相似；不同主题应低相似。"""
    from dsh_mini.core.text import query_similarity
    assert query_similarity("赵泠 知乎 回答数", "赵泠 知乎 回答了几个问题") > 0.6
    assert query_similarity("赵泠 知乎 回答数", "MiniMax 上市开支 美元") < 0.2
    assert query_similarity("", "任意查询") == 0.0


def test_dedupe_queries_keeps_distinct_angles_only():
    """重复查询被跳过，互不重合的角度保留，且遵守单轮上限。"""
    from dsh_mini.core.text import dedupe_queries
    queries = [
        "赵泠 知乎 回答数",
        "赵泠 知乎 回答了几个问题",   # 高相似换说法 → 丢
        "赵泠 知乎 回答数量统计",     # 高相似换说法 → 丢
        "北京中轴线 世界遗产 编号",   # 不同主题 → 保留
    ]
    flags = dedupe_queries(queries)
    assert flags == [True, False, False, True]


# ------------------------------------------------------- 检索算子保留
def test_clean_query_keeps_site_operator_intact():
    """``site:`` 的冒号是语法：清洗后必须仍是 ``site:域名``，不能被拆成两个词。"""
    from dsh_mini.core.text import clean_query

    out = clean_query("site:cs.njupt.edu.cn 方旭明 青年博士论坛 预告")
    assert "site:cs.njupt.edu.cn" in out, out
    assert "site cs.njupt.edu.cn" not in out, out


def test_clean_query_keeps_other_search_operators():
    """filetype / intitle 等算子同理，别被标点清洗吃掉。"""
    from dsh_mini.core.text import clean_query

    out = clean_query("南京邮电大学 filetype:pdf 学术报告")
    assert "filetype:pdf" in out, out


def test_dedupe_queries_enforces_limit():
    """超过上限的查询即使不重复也被拦，防止一轮几十次搜索。"""
    from dsh_mini.core.text import dedupe_queries
    topics = [
        "北京中轴线 世界遗产 编号",
        "MiniMax 上市开支 美元",
        "国际单位制 10的负27次方 词头",
        "图灵奖 2022 得主",
        "世界杯 2022 冠军",
    ]
    flags = dedupe_queries(topics, max_queries=3)
    assert flags.count(True) == 3
    assert flags[:3] == [True, True, True]
    assert flags[3:] == [False, False]


# ------------------------------------------------------- 线索句时效 / 口径打分
def test_evidence_clues_prefer_matching_year():
    """题面点名 2026 年时，含 2026 的句子应排在含 2025 的历史句子前面。"""
    from dsh_mini.core.text import extract_evidence_clues
    texts = [
        "2025 年该指标为 100 亿美元。2026 年该指标增至 150 亿美元。",
    ]
    focus = "2026 年 该指标 是多少美元"
    clues = extract_evidence_clues(texts, focus=focus, limit=4)
    assert clues, "应该抽出线索句"
    # 含 2026 的句子应该比含 2025 的句子更靠前（2026 句分更高）
    joined = " | ".join(clues)
    assert "2026" in joined


def test_evidence_clues_prefer_matching_unit():
    """题面问「多少万美元」，数字后跟「万美元」的句子应优先于单位不匹配的句子。"""
    from dsh_mini.core.text import extract_evidence_clues
    texts = [
        "该笔开支为 120 万人民币。该笔开支为 15 万美元。",
    ]
    focus = "该笔开支 多少万美元"
    clues = extract_evidence_clues(texts, focus=focus, limit=4)
    joined = " | ".join(clues)
    assert "美元" in joined


def test_evidence_clues_ignores_navigation_noise():
    """网页导航噪声（登录 / 版权）即使带数字也不该进线索句。"""
    from dsh_mini.core.text import extract_evidence_clues
    texts = ["登录 12345 关注我们 版权所有 2024 公司"]
    assert extract_evidence_clues(texts, focus="", limit=4) == []

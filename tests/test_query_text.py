"""查询打分（score_overlap）的单元测试：覆盖率口径，纯函数无网络。"""

from __future__ import annotations

from dsh_mini.core.text import score_overlap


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

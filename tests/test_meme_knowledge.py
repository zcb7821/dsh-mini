"""梗知识层（core/knowledge/memes.py）测试：纯数据 + 纯函数，不联网。"""

from __future__ import annotations

from dsh_mini.core.knowledge import MEMES, find_meme, find_memes, meme_context


def test_find_meme_matches_known_meme():
    meme = find_meme("牛来是啥原因急得喊妈妈？")

    assert meme is not None
    assert meme.key == "牛来"
    assert "喊妈妈" in meme.summary


def test_find_memes_returns_all_hits_in_table_order():
    keys = [meme.key for meme in find_memes("猫 meme 版《小跳蛙》链接")]

    # 同一句话里两个梗都要被认出来，方便同时补两条检索词
    assert keys == ["猫meme", "小跳蛙"]


def test_find_meme_is_case_insensitive_for_latin_names():
    assert find_meme("BALENCIAGA 西游记").key == "巴黎世家"
    assert find_meme("balenciaga 西游记").key == "巴黎世家"


def test_find_meme_returns_none_for_unrelated_text():
    assert find_meme("今天天气不错") is None


def test_meme_context_renders_summary_and_origin():
    text = meme_context("咕咕嘎嘎是那个角色？")

    assert "咕咕嘎嘎" in text
    assert "出处" in text


def test_meme_table_entries_are_well_formed():
    """防止加新梗时漏字段：key / 正则 / 解释 / 检索词都得有。"""
    for meme in MEMES:
        assert meme.key.strip()
        assert meme.pattern.strip()
        assert meme.summary.strip()
        assert meme.search.strip(), f"{meme.key} 缺少检索补充词"


# ------------------------------------------------------- 检索词补全（expand_query）
def test_expand_query_adds_registered_meme_context_words():
    """真实模型只写「咕咕嘎嘎」也搜得准：工具侧补上「什么梗 / 出处」。"""
    from dsh_mini.core.text import expand_query

    query = expand_query("咕咕嘎嘎")

    assert query.startswith("咕咕嘎嘎")
    assert "什么梗" in query or "梗" in query
    assert "出处" in query


def test_expand_query_covers_memes_missing_from_table():
    """梗表里没有的新梗也要按「梗 + 出处」搜，而不是只搜光秃秃的名字。"""
    from dsh_mini.core.text import expand_query

    query = expand_query("新出的那个什么梗")

    assert "出处" in query


def test_expand_query_keeps_plain_keyword_untouched():
    from dsh_mini.core.text import expand_query

    assert expand_query("qwen3 1.7B gsm8k") == "qwen3 1.7B gsm8k"

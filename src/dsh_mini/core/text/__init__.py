"""文本处理的小工具（目前只有查询清洗）。"""

from __future__ import annotations

from .query_text import (
    INTENT_NOISE,
    clean_query,
    expand_query,
    looks_like_block_page,
    looks_like_sentence,
    polish_query,
    score_overlap,
    strip_intent_words,
    terms,
)

__all__ = [
    "INTENT_NOISE",
    "clean_query",
    "expand_query",
    "looks_like_block_page",
    "looks_like_sentence",
    "polish_query",
    "score_overlap",
    "strip_intent_words",
    "terms",
]

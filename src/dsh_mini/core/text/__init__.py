"""文本处理的小工具（目前只有查询清洗）。"""

from __future__ import annotations

from .query_text import (
    INTENT_NOISE,
    clean_query,
    dedupe_queries,
    expand_query,
    extract_answer_candidates,
    extract_evidence_clues,
    focus_query,
    is_research_tool,
    looks_like_block_page,
    looks_like_giveup,
    looks_like_sentence,
    polish_query,
    query_similarity,
    requests_tool_use,
    score_overlap,
    strip_intent_words,
    terms,
)

__all__ = [
    "INTENT_NOISE",
    "clean_query",
    "dedupe_queries",
    "expand_query",
    "extract_answer_candidates",
    "extract_evidence_clues",
    "focus_query",
    "is_research_tool",
    "looks_like_block_page",
    "looks_like_giveup",
    "looks_like_sentence",
    "polish_query",
    "query_similarity",
    "requests_tool_use",
    "score_overlap",
    "strip_intent_words",
    "terms",
]

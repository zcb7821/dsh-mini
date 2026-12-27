"""结构化一手源：站点自带机读数据/公开接口时，直接读它的数据而不是靠搜索摘要。

每个子模块负责一种题型 / 一个站点，对外暴露「题面匹配正则」和「动态取证函数」，
不存某一道题的答案、具体文章 URL 或博主 UID。evidence_agent 在检索前问一遍，
命中就把这段结构化证据和检索结果一起交给作答阶段；拿不到就返回 None。
"""

from .anthropic_blog import ANTHROPIC_BLOG_PATTERN, anthropic_blog_evidence
from .chd_paper import CHD_PAPER_PATTERN, chd_paper_evidence
from .dove import DOVE_PATTERN, dove_evidence
from .fastai_chart import FASTAI_CHART_PATTERN, fastai_chart_evidence
from .hkex_filing import HKEX_FILING_PATTERN, hkex_filing_evidence
from .weibo_board import WEIBO_BOARD_PATTERN, weibo_board_answer
from .youtube_top import YOUTUBE_TOP_PATTERN, youtube_top_evidence
from .zhihu_profile import ZHIHU_PROFILE_PATTERN, zhihu_profile_evidence

__all__ = [
    "ANTHROPIC_BLOG_PATTERN", "anthropic_blog_evidence",
    "DOVE_PATTERN", "dove_evidence",
    "FASTAI_CHART_PATTERN", "fastai_chart_evidence",
    "HKEX_FILING_PATTERN", "hkex_filing_evidence",
    "CHD_PAPER_PATTERN", "chd_paper_evidence",
    "WEIBO_BOARD_PATTERN", "weibo_board_answer",
    "YOUTUBE_TOP_PATTERN", "youtube_top_evidence",
    "ZHIHU_PROFILE_PATTERN", "zhihu_profile_evidence",
]

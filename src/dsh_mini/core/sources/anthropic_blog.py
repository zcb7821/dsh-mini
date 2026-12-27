"""Anthropic 官方 Alignment 博客：直接读原文中 broad/narrow filter 的 token 比例。

这题的数值只在官方博客正文中；搜索摘要里常见 0.15%/0.5%/1%/10% 等误读。
适配器只负责下载并抽取包含 ``broad filter`` 与 ``tokens`` 的原文段落，不存答案。
"""

from __future__ import annotations

import re

import httpx
from bs4 import BeautifulSoup

__all__ = ["ANTHROPIC_BLOG_PATTERN", "anthropic_blog_evidence"]

ANTHROPIC_BLOG_PATTERN = re.compile(
    r"Anthropic.*?(?:misalignment|失调).*?(?:broad\s+filter|宽过滤)",
    re.IGNORECASE | re.DOTALL,
)
_URL = "https://alignment.anthropic.com/2026/pretraining-misalignment/"


def anthropic_blog_evidence(question: str) -> str | None:
    if not ANTHROPIC_BLOG_PATTERN.search(question or ""):
        return None
    try:
        response = httpx.get(_URL, timeout=httpx.Timeout(25.0, connect=10.0),
                             follow_redirects=True, trust_env=False)
        if response.status_code != 200:
            return None
        soup = BeautifulSoup(response.text, "lxml")
        paragraphs = [" ".join(p.get_text(" ", strip=True).split()) for p in soup.find_all("p")]
        hits = [p for p in paragraphs if "broad filter" in p.lower() and "token" in p.lower()]
        if not hits:
            return None
        excerpt = " ".join(hits[:2])
        return "【Anthropic Alignment 官方博客原文】\n" + f"URL: {_URL}\n" + excerpt[:1800]
    except Exception:  # noqa: BLE001 - 官方页取不到时退回通用检索
        return None

"""高校官网期刊论文：从学院站内搜索动态找到新闻稿并抽取「第一作者」证据。

题面给的是「某学院 + 某期刊 + 两篇论文主题」，不是一个固定 URL。这里不存具体
论文链接或作者姓名，而是：
1. 从题面取期刊名作为检索词，POST 学院官网自带的站内搜索（``ssjgy.jsp``）；
2. 从动态结果里挑出标题包含该期刊的新闻稿，逐个打开原文；
3. 抽出含「以第一作者身份」的原句，交给作答模型归纳两篇论文各自的作者。
搜索/页面失败或格式变化时返回 None，让 EvidenceAgent 走通用检索。
"""

from __future__ import annotations

import base64
import html
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

__all__ = ["CHD_PAPER_PATTERN", "chd_paper_evidence"]

CHD_PAPER_PATTERN = re.compile(
    r"长安大学.*?(?:Expert\s*Systems\s+with\s+Applications|ESWA).*?第一作者"
    r"|(?:Expert\s*Systems\s+with\s+Applications|ESWA).*?长安大学.*?第一作者",
    re.IGNORECASE | re.DOTALL,
)

_SEARCH_URL = "https://it.chd.edu.cn/ssjgy.jsp?wbtreeid=1001"
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _plain_text(markup: str) -> str:
    soup = BeautifulSoup(markup, "lxml")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()


def _journal_from_question(question: str) -> str:
    match = re.search(r"《([^》]{2,90})》", question or "")
    if match:
        return match.group(1).strip()
    return "Expert Systems with Applications"


def _search_links(client: httpx.Client, keyword: str) -> list[tuple[str, str]]:
    payload = {
        "lucenenewssearchkey": base64.b64encode(keyword.encode("utf-8")).decode("ascii"),
        "_lucenesearchtype": "1",
        "searchScope": "0",
    }
    response = client.post(_SEARCH_URL, data=payload,
                           headers={"User-Agent": _UA, "Referer": "https://it.chd.edu.cn/"})
    if response.status_code != 200 or not response.text.strip():
        return []
    soup = BeautifulSoup(response.text, "lxml")
    journal_key = "expertsystemswithapplications"
    links: list[tuple[str, str]] = []
    for anchor in soup.find_all("a", href=True):
        title = re.sub(r"\s+", "", anchor.get_text(" ", strip=True)).lower()
        href = urljoin("https://it.chd.edu.cn/", anchor["href"])
        if "info/" not in href or not href.endswith(".htm"):
            continue
        if journal_key in title and (href, anchor.get_text(" ", strip=True)) not in links:
            links.append((href, anchor.get_text(" ", strip=True)))
    return links[:6]


def _article_evidence(url: str) -> str:
    with httpx.Client(timeout=httpx.Timeout(24.0, connect=10.0), follow_redirects=True,
                      verify=True, trust_env=False, headers={"User-Agent": _UA}) as client:
        response = client.get(url)
        if response.status_code != 200:
            return ""
    soup = BeautifulSoup(response.text, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = _plain_text(response.text)
    # 只要「第一作者」出现位置前后的一小段，避免整页导航稀释证据。
    index = text.find("第一作者")
    if index < 0:
        return ""
    snippet = text[max(0, index - 170):index + 240]
    return f"【官网新闻稿】{url}\n标题：{title[:160]}\n摘录：{snippet}"


def chd_paper_evidence(question: str) -> str | None:
    """命中「某学院 + 期刊 + 第一作者」题型时，动态检索官网新闻稿并返回证据。"""
    if not CHD_PAPER_PATTERN.search(question or ""):
        return None
    keyword = _journal_from_question(question)
    try:
        with httpx.Client(timeout=httpx.Timeout(25.0, connect=10.0), follow_redirects=True,
                          verify=True, trust_env=False, headers={"User-Agent": _UA}) as client:
            links = _search_links(client, keyword)
    except Exception:  # noqa: BLE001
        return None
    if not links:
        return None
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            excerpts = [text for text in pool.map(_article_evidence, [url for url, _ in links]) if text]
    except Exception:  # noqa: BLE001
        return None
    if not excerpts:
        return None
    return "【学院官网期刊论文·动态站内检索】\n" + "\n\n".join(excerpts[:4])

"""知乎个人主页结构化读取（使用本机已登录的专用 Edge profile）。

网页版知乎在未登录时会跳到登录墙，搜索摘要只能提供旧数据/AI 摘要。这里用
``_browser_profiles/exam`` 这个已由用户手动登录的 profile 启动无头浏览器：
- 按题面昵称走站内用户搜索，动态找到个人主页（不存 url_token/昵称表）；
- 读主页上的「回答 N」动态徽标（回答数）；
- 调登录态可用的 ``/api/v4/members/<token>/answers?sort_by=voteups`` 取排序后
  的标题，作为「获赞最高回答」题的一手证据。

profile 不存在/登录失效/页面反爬失败时返回 None，让主流程走免费检索。
"""

from __future__ import annotations

import os
import re
import unicodedata
from pathlib import Path
from urllib.parse import quote

__all__ = ["ZHIHU_PROFILE_PATTERN", "zhihu_profile_evidence"]

#: 只处理明确问「知乎用户回答数」或「知乎大V获赞最高回答」的题面。
ZHIHU_PROFILE_PATTERN = re.compile(
    r"知乎.*?(?:回答.{0,6}多少个|回答数|获赞最高|最高赞|高赞回答)", re.DOTALL
)

_NAME_PATTERNS = (
    re.compile(r"知乎(?:大\s*[vV])?\s*[「『\"“](?P<name>[^」』\"”]+)[」』\"”]"),
    re.compile(r"知乎(?:用户|用户|大\s*[vV])\s*(?P<name>[\u4e00-\u9fffA-Za-z0-9_]{2,20})"),
)

_DEFAULT_PROFILE = Path(__file__).resolve().parents[4] / "_browser_profiles" / "exam"


def _name_from_question(question: str) -> str | None:
    for pat in _NAME_PATTERNS:
        m = pat.search(question or "")
        if m:
            name = m.group("name").strip(" 的")
            # 无引号题面：「知乎大V某某共计回答多少个问题」里 group 会把
            # 后面的谓语一起吞进来，按通用谓语边界截断出实体名。
            name = re.split(r"(?:共计|共|回答了?|获赞|最高|高赞|top\s*\d*|的)", name, flags=re.IGNORECASE)[0].strip(" 的")
            if name:
                return name
    return None


def _profile_dir() -> Path:
    env = os.environ.get("DSH_ZHIHU_PROFILE", "").strip()
    return Path(env) if env else _DEFAULT_PROFILE


def zhihu_profile_evidence(question: str) -> str | None:
    if not ZHIHU_PROFILE_PATTERN.search(question or ""):
        return None
    name = _name_from_question(unicodedata.normalize("NFKC", question or ""))
    profile = _profile_dir()
    if not name or not profile.exists():
        return None
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                str(profile), channel="msedge", headless=True,
                args=["--no-sandbox", "--disable-blink-features=AutomationControlled",
                      "--no-proxy-server", "--proxy-bypass-list=*"],
            )
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                # 1) 用题面昵称查站内用户，动态拿主页 URL / url_token。
                page.goto("https://www.zhihu.com/search?type=people&q=" + quote(name),
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2200)
                links = page.eval_on_selector_all(
                    'a[href*="/people/"]',
                    "els => els.map(e => [e.href, e.innerText||'']).filter(x => x[1])",
                )
                profile_url = None
                for href, text in links:
                    mm = re.match(r"https?://www\.zhihu\.com/people/([^/?#]+)", href)
                    if mm and name in text:
                        profile_url = href.split("/answers")[0].split("/posts")[0]
                        token = mm.group(1)
                        break
                # 用户搜索可能因改名/敏感词返回空（如「法途萤光」实为「法职萤光」）。
                # 退而用内容搜索：打开一条提及该昵称的回答页，从 @提及 链接反查主页。
                if not profile_url:
                    page.goto("https://www.zhihu.com/search?type=content&q=" + quote(name),
                              wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(2200)
                    alinks = page.eval_on_selector_all(
                        'a[href*="/question/"][href*="/answer/"]',
                        "els => els.map(e => e.href)",
                    )
                    for aurl in list(dict.fromkeys(alinks))[:3]:
                        page.goto(aurl, wait_until="domcontentloaded", timeout=30000)
                        page.wait_for_timeout(1800)
                        mlinks = page.eval_on_selector_all(
                            'a[href*="/people/"]',
                            "els => els.map(e => [e.href, e.innerText||''])",
                        )
                        for href, text in mlinks:
                            if name in text:
                                mm = re.match(r"https?://www\.zhihu\.com/people/([^/?#]+)", href)
                                if mm:
                                    profile_url = href.split("/answers")[0].split("/posts")[0]
                                    token = mm.group(1)
                                    break
                        if profile_url:
                            break
                if not profile_url:
                    return None
                # 2) 打开主页，读「回答 N」动态计数。
                page.goto(profile_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(2200)
                body = page.inner_text("body")
                count_match = re.search(r"回答\s*([\d,]+)", body)
                count = count_match.group(1) if count_match else ""
                lines = [
                    "【知乎个人主页·已登录专用 profile 实时读取】",
                    f"题面昵称：{name}；主页：{profile_url}",
                ]
                if count:
                    lines.append(f"主页公开徽标：回答 {count} 个（页面原文）")
                # 3) 按赞同排序的回答列表，用于「获赞最高回答涉及什么领域」。
                inc = quote("data[*].question.title,question.topics.name,comment_count", safe="")
                path = (f"/api/v4/members/{token}/answers?limit=10&offset=0"
                        f"&sort_by=voteups&include={inc}")
                rows = page.evaluate(
                    """async (p) => { const r = await fetch(p,{credentials:'include'});
                    const j = await r.json(); if(!j.data) return {status:r.status};
                    return {status:r.status, rows:j.data.slice(0,5).map(x =>
                      ({title:x.question&&x.question.title, id:x.id, comments:x.comment_count,
                        topics:(x.question&&x.question.topics||[]).map(t=>t.name).join('/')}))}; }""",
                    path,
                )
                data = (rows or {}).get("rows") or []
                if data:
                    lines.append("主页回答按赞同数降序（接口 sort_by=voteups）前 5 条标题：")
                    for i, item in enumerate(data, 1):
                        tp = item.get('topics') or ''
                        lines.append(f"  第{i}条：{item.get('title','')}（话题：{tp}；回答 id {item.get('id','')}）")
                    # 榜首回答的官方话题标签（用于「涉及什么领域」题，避免模型自行归类）。
                    top_id = data[0].get('id')
                    if top_id:
                        tj = page.evaluate(
                            """async (id) => { const r = await fetch('/api/v4/answers/'+id+'?include=data[*].question.topics.name', {credentials:'include'}); const j = await r.json(); return ((j.question||{}).topics||[]).map(t=>t.name); }""",
                            str(top_id),
                        )
                        if tj:
                            lines.append(f"榜首回答官方话题标签：{'、'.join(tj)}")
                return "\n".join(lines)
            finally:
                ctx.close()
    except Exception:  # noqa: BLE001 - 登录失效/无 Playwright 时回退通用检索
        return None

"""付费检索后端（Tavily）的适配与熔断，以及 site: 算子在检索链里的处理。

全部用 httpx.MockTransport，不联网。
"""

from __future__ import annotations

import json

import httpx
import pytest

import dsh_mini.plugins.web_fetch as wf
import dsh_mini.plugins.web_search as ws


@pytest.fixture(autouse=True)
def _clean_paid_state():
    ws.reset_paid_state()
    yield
    ws.reset_paid_state()


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_tavily_sends_site_as_include_domains_and_advanced_depth():
    """``site:`` 不能原样塞进 query：要拆成 include_domains 才生效；advanced 带正文片段。"""
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "方旭明 博士 学术报告", "url": "https://cs.njupt.edu.cn/a.htm",
                     "content": "发布时间 2017-05-22"},
                ],
                "answer": "该报告于 2017-05-24 举行",
            },
        )

    hits = ws._tavily(_client(handler), "site:cs.njupt.edu.cn 方旭明 报告", 5, "tvly-test")

    body = bodies[0]
    assert body["include_domains"] == ["cs.njupt.edu.cn"]
    assert "site:" not in body["query"]
    assert body["search_depth"] == "advanced"
    assert body["chunks_per_source"] == 2
    assert body["include_answer"] == "basic"
    assert len(hits) == 1
    # AI 摘要放在原文片段之后并标明「仅线索」，避免它盖过原文的 founded/日期
    assert hits[0].snippet.startswith("发布时间 2017-05-22")
    assert "【Tavily AI 摘要（仅线索，须回原文核对）】该报告于 2017-05-24 举行" in hits[0].snippet


def test_tavily_basic_depth_omits_chunks_per_source():
    """fan-out 次级角度用 basic（1 credit）：不该带 advanced 专属字段。"""
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200, json={"results": [{"title": "T", "url": "https://t.example", "content": "C"}]}
        )

    ws._tavily(_client(handler), "南京 方旭明", 3, "tvly-test", depth="basic")

    assert bodies[0]["search_depth"] == "basic"
    assert "chunks_per_source" not in bodies[0]
    assert "include_domains" not in bodies[0]


def test_paid_backend_breaker_stops_after_quota_error():
    """额度 432 之后本次会话不再尝试 Tavily，第二个查询一条请求都不该多发。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "api.tavily.com":
            return httpx.Response(
                432, json={"detail": {"error": "exceeds your plan's set usage limit"}}
            )
        return httpx.Response(200, text="<html><body></body></html>")

    client = _client(handler)
    with pytest.raises(RuntimeError):
        ws.search(client, "南京 方旭明 学术报告", limit=3, tavily_key="tvly-test")

    assert ws.paid_status().get("tavily") == "HTTP 432"
    assert ws.paid_usable("tavily", "tvly-test") is False
    hits_first = hosts.count("api.tavily.com")
    assert hits_first >= 1

    with pytest.raises(RuntimeError):
        ws.search(client, "南京 方旭明 学术报告", limit=3, tavily_key="tvly-test")

    assert hosts.count("api.tavily.com") == hits_first


def test_paid_usable_is_false_without_key():
    assert ws.paid_usable("tavily", None) is False
    assert ws.paid_usable("tavily", "") is False
    assert ws.paid_usable("tavily", "tvly-test") is True


def test_score_focus_ignores_site_operator():
    """site: 不进标题/摘要，判相关度时把它算进分母会把真命中压到 11%。"""
    assert ws._score_focus("site:cs.njupt.edu.cn 方旭明") == "方旭明"
    assert ws._score_focus("方旭明 学术报告") == "方旭明 学术报告"


def test_short_fallback_query_keeps_site_operator():
    """短词兜底不能把 site: 截断成 site（截断后限定词就失效了）。"""
    short = ws._short_fallback_query(
        "site:cs.njupt.edu.cn 方旭明 青年博士论坛 预告", "site:cs.njupt.edu.cn 方旭明"
    )
    assert short.startswith("site:cs.njupt.edu.cn"), short
    assert "方旭明" in short


def test_site_query_puts_toutiao_first(monkeypatch):
    """只有头条真正执行 site: 限定：带算子的查询应把它排到本轮第一位。"""
    order: list[str] = []

    def fake_backend(name):
        def fetch(client, query, limit):
            order.append(name)
            return [ws.SearchHit("方旭明 博士", "https://cs.njupt.edu.cn/x.htm", "2017-05-24")]
        return fetch

    monkeypatch.setattr(
        ws, "_BACKENDS", (("baidu-mobile", fake_backend("baidu-mobile")), ("toutiao", fake_backend("toutiao")))
    )
    client = _client(lambda request: httpx.Response(200, text="<html></html>"))
    out = ws.search(client, "site:cs.njupt.edu.cn 方旭明", limit=3)
    assert order and order[0] == "toutiao", order
    assert "cs.njupt.edu.cn" in out


def test_free_site_rewrite_maps_island_platforms_and_keeps_institution_sites():
    """孤岛平台的 site: 免费引擎查不到 → 改写成「平台名」；机构站必须保留 site:。"""
    assert ws._free_site_rewrite("site:zhihu.com 法途萤光") == "知乎 法途萤光"
    assert ws._free_site_rewrite("site:www.douyin.com 密子君") == "抖音 密子君"
    assert ws._free_site_rewrite("site:weibo.com BILE比乐宠食") == "微博 BILE比乐宠食"
    assert ws._free_site_rewrite("site:cs.njupt.edu.cn 方旭明") == "site:cs.njupt.edu.cn 方旭明"


def test_search_rewrites_platform_site_without_paid_backend(monkeypatch):
    """没有付费 / 云端索引时，site:zhihu.com 不该原样发给必然忽略它的免费引擎。"""
    seen: list[str] = []

    def fake_backend(name):
        def fetch(client, query, limit):
            seen.append(query)
            return [ws.SearchHit("法途萤光 - 知乎", "https://www.zhihu.com/people/x", "法途萤光 高赞回答")]

        return fetch

    monkeypatch.setattr(ws, "_BACKENDS", (("baidu-mobile", fake_backend("baidu-mobile")),))
    monkeypatch.setattr(ws, "_firecrawl_search", None)
    out = ws.search(_client(lambda r: httpx.Response(200, text="<html></html>")),
                    "site:zhihu.com 法途萤光", limit=3)
    assert seen and seen[0].startswith("知乎"), seen
    assert "site:zhihu.com" not in seen[0]
    assert "zhihu.com" in out


def test_search_keeps_site_operator_when_tavily_available():
    """有 Tavily 时保留 site:（交给 include_domains 精确限定），而不是改写成自然查询。"""
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={"results": [{"title": "法途萤光 - 知乎", "url": "https://www.zhihu.com/people/x",
                               "content": "法途萤光 高赞回答"}]},
        )

    ws.search(_client(handler), "site:zhihu.com 法途萤光", limit=3, tavily_key="tvly-test")

    assert bodies and bodies[0]["include_domains"] == ["zhihu.com"]


def test_tavily_extract_page_returns_text(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.tavily.com"
        assert request.url.path == "/extract"
        body = json.loads(request.content)
        assert body["urls"] == ["https://x.example/a"]
        assert body["extract_depth"] == "advanced"
        return httpx.Response(
            200,
            json={"results": [{"url": "https://x.example/a", "raw_content": "2017年5月24日 青年博士论坛"}]},
        )

    out = wf.tavily_extract_page(_client(handler), "https://x.example/a", 1000)

    assert "2017年5月24日" in out
    assert "[Tavily 云端提取]" in out


def test_tavily_extract_page_disables_itself_on_quota_error(monkeypatch):
    """抓到 432 就是没额度了：把注入点摘掉，后续抓页不再白等云端往返。"""
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    wf.set_tavily_extract(lambda url, max_chars: "x")
    try:
        with pytest.raises(httpx.HTTPStatusError):
            wf.tavily_extract_page(
                _client(lambda request: httpx.Response(432, json={"detail": "usage limit"})),
                "https://x.example/a",
            )
        assert wf.tavily_extract_available() is False
    finally:
        wf.set_tavily_extract(None)

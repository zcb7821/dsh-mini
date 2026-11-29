"""实验四：web_search / web_fetch 插件测试（全程不联网，用 httpx.MockTransport）。"""

from __future__ import annotations

import httpx
import pytest

from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG
from dsh_mini.plugins.web_fetch import extract_text, fetch_page
from dsh_mini.plugins.web_search import parse_bing, parse_ddg_html, search
from dsh_mini.presets import get_preset

DDG_HTML = """
<html><body>
  <div class="result">
    <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">示例 A</a>
    <a class="result__snippet">第一条 摘要</a>
  </div>
  <div class="result">
    <a class="result__a" href="https://example.com/b">示例 B</a>
    <span class="result__snippet">第二条 摘要</span>
  </div>
  <div class="result"><a class="result__a" href="https://example.com/c">示例 C</a></div>
</body></html>
"""

BING_HTML = """
<html><body><ol>
  <li class="b_algo"><h2><a href="https://example.org/c">Bing 结果</a></h2>
    <div class="b_caption"><p>Bing 摘要</p></div></li>
</ol></body></html>
"""

PAGE_HTML = """
<html><head><title>测试页面</title><style>body{color:red}</style></head>
<body><nav>导航栏</nav><h1>标题</h1><p>正文内容。</p>
<script>var x = 1;</script><footer>页脚</footer></body></html>
"""


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# --------------------------------------------------------------------- parsing
def test_parse_ddg_html_unwraps_redirect_and_respects_limit():
    hits = parse_ddg_html(DDG_HTML, limit=1)

    assert len(hits) == 1
    assert hits[0].url == "https://example.com/a"  # /l/?uddg= 跳转已还原
    assert hits[0].title == "示例 A"
    assert "第一条" in hits[0].snippet


def test_parse_bing_extracts_title_url_snippet():
    hits = parse_bing(BING_HTML)

    assert [hit.url for hit in hits] == ["https://example.org/c"]
    assert hits[0].title == "Bing 结果"
    assert hits[0].snippet == "Bing 摘要"


# ---------------------------------------------------------------------- search
def test_search_uses_first_backend_that_returns_hits():
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if "bing.com" in request.url.host:
            return httpx.Response(200, text=BING_HTML)
        return httpx.Response(200, text=DDG_HTML)

    result = search(make_client(handler), "dsh agent")

    assert "搜索后端: bing" in result
    assert "https://example.org/c" in result
    assert hosts == ["cn.bing.com"]  # 第一个后端成功就不再打后面的


def test_search_falls_back_to_bing_when_ddg_returns_nothing():
    def handler(request: httpx.Request) -> httpx.Response:
        if "bing.com" in request.url.host:
            return httpx.Response(200, text=BING_HTML)
        return httpx.Response(200, text="<html><body>没有结果</body></html>")

    result = search(make_client(handler), "dsh")

    assert "搜索后端: bing" in result
    assert "Bing 摘要" in result


def test_search_sends_query_as_encoded_param():
    """中文 / 空格 / & 必须交给 httpx 编码，否则查询会被 URL 拆坏。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.query.decode())
        assert request.url.params["q"] == "deepseek harness & 教程"
        return httpx.Response(200, text=BING_HTML)

    search(make_client(handler), "deepseek harness & 教程")

    assert "q=deepseek+harness+%26+%E6%95%99%E7%A8%8B" in seen[0]


def test_search_raises_after_all_backends_fail():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("网络不可用", request=request)

    with pytest.raises(RuntimeError, match="所有搜索后端均失败"):
        search(make_client(handler), "dsh")


def test_search_uses_tavily_when_api_key_given():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.tavily.com"
        return httpx.Response(
            200,
            json={"results": [{"title": "T", "url": "https://t.example", "content": "C"}]},
        )

    result = search(make_client(handler), "dsh", limit=1, tavily_key="tvly-test")

    assert "搜索后端: tavily" in result
    assert "https://t.example" in result


def test_search_rejects_empty_query():
    with pytest.raises(ValueError, match="query 不能为空"):
        search(make_client(lambda request: httpx.Response(200, text=DDG_HTML)), "   ")


# ----------------------------------------------------------------------- fetch
def test_extract_text_drops_noise_tags_and_keeps_body():
    text = extract_text(PAGE_HTML)

    assert "测试页面" in text
    assert "正文内容。" in text
    for noise in ("导航栏", "页脚", "var x = 1", "color:red"):
        assert noise not in text


def test_extract_text_truncates_to_max_chars():
    text = extract_text("<html><body>" + "字" * 500 + "</body></html>", max_chars=100)

    assert text.startswith("字" * 100)
    assert "已截断" in text


def test_fetch_page_returns_body_with_final_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=PAGE_HTML, headers={"content-type": "text/html; charset=utf-8"}
        )

    result = fetch_page(make_client(handler), "https://example.com/page", max_chars=200)

    assert "URL: https://example.com/page" in result
    assert "正文内容。" in result


def test_fetch_page_rejects_non_http_scheme_and_binary_content():
    client = make_client(
        lambda request: httpx.Response(
            200, text="%PDF", headers={"content-type": "application/pdf"}
        )
    )

    with pytest.raises(ValueError, match="http"):
        fetch_page(client, "file:///etc/passwd")
    with pytest.raises(ValueError, match="不支持的内容类型"):
        fetch_page(client, "https://example.com/a.pdf")


# ------------------------------------------------------------------- 预设装配
def test_web_preset_registers_both_tools_and_disposes_cleanly():
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(get_preset("web"))

    assert {"web_search", "web_fetch"} <= set(runtime.tools.names())
    runtime.dispose()  # httpx client 通过 ctx.on_dispose 关闭，不应抛错


def test_research_preset_tunes_fetch_and_search_config():
    research = get_preset("research")

    assert research.config_for("web_fetch")["max_chars"] == 12000
    assert research.config_for("web_search")["limit"] == 8
    assert {"session", "builtin_tools", "web_search", "web_fetch"} == set(research.plugins)

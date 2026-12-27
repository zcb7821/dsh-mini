"""web_firecrawl 插件测试（全程不联网，用 httpx.MockTransport）。"""

from __future__ import annotations

import httpx
import pytest

from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG
from dsh_mini.plugins.web_firecrawl import WebFirecrawlPlugin, scrape_page
from dsh_mini.plugins.web_fetch import set_firecrawl_scrape


@pytest.fixture(autouse=True)
def _reset_firecrawl_injection():
    """web_fetch 的云端抓取注入是模块级状态，每个测试后必须清掉，
    否则会泄漏到其它 web_fetch 测试、让它们误走云端兜底分支。"""
    set_firecrawl_scrape(None)
    yield
    set_firecrawl_scrape(None)


def _runtime_with(client=None, config=None):
    """装一个 web_firecrawl 插件，返回 Runtime；可注入 MockTransport client。"""
    rt = Runtime(catalog=PLUGIN_CATALOG)
    cfg = dict(config or {})
    if client is not None:
        cfg["client"] = client
    rt.load("web_firecrawl", cfg)
    return rt


def _mock_client(json_payload, status=200):
    """构造一个对任意请求都返回固定 JSON 的 MockTransport 客户端。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=json_payload, request=request)

    return httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.firecrawl.dev")


# --------------------------------------------------------------------------- 注册行为

def test_no_key_registers_no_tool(monkeypatch):
    """没配 FIRECRAWL_API_KEY 时，插件静默跳过，不注册 web_firecrawl 工具。"""
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    rt = _runtime_with()
    assert "web_firecrawl" not in rt.tools.names()


def test_key_registers_tool(monkeypatch):
    """配了 key 才注册 web_firecrawl 工具。"""
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    rt = _runtime_with()
    assert "web_firecrawl" in rt.tools.names()


def test_key_from_config(monkeypatch):
    """key 也能从预设 config 里来（不依赖环境变量）。"""
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    rt = _runtime_with(config={"api_key": "fc-cfg"})
    assert "web_firecrawl" in rt.tools.names()


# --------------------------------------------------------------------------- scrape_page

def test_scrape_success_returns_markdown():
    client = _mock_client(
        {"success": True, "data": {"markdown": "# 标题\n\n正文内容 123"}}
    )
    out = scrape_page(client, "https://example.com/page")
    assert out.startswith("URL: https://example.com/page")
    assert "正文内容 123" in out


def test_scrape_truncates_long_body():
    long_text = "x" * 10000
    client = _mock_client({"success": True, "data": {"markdown": long_text}})
    out = scrape_page(client, "https://example.com", max_chars=100)
    assert "已截断" in out
    assert len(out) < 200


def test_scrape_success_false_raises():
    client = _mock_client({"success": False, "error": "rate limited"}, status=200)
    with pytest.raises(httpx.HTTPStatusError):
        scrape_page(client, "https://example.com")


def test_scrape_empty_body_raises():
    client = _mock_client({"success": True, "data": {"markdown": ""}})
    with pytest.raises(httpx.HTTPStatusError):
        scrape_page(client, "https://example.com")


# --------------------------------------------------------------------------- 工具降级提示

def test_tool_http_error_gives_fallback_hint(monkeypatch):
    """云端 403 时，工具返回「改走 web_fetch」的降级提示，而不是抛异常卡死。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"success": False, "error": "blocked"}, request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.firecrawl.dev")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    rt = _runtime_with(client=client)

    tool = rt.tools.get("web_firecrawl")
    out = tool.handler("https://example.com/blocked")
    assert "web_fetch" in out
    assert "不要再用 web_firecrawl" in out


def test_tool_network_error_gives_hint(monkeypatch):
    """连不上云 API（网络错误）时，提示环境可能到不了 firecrawl 云。"""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://api.firecrawl.dev")
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    rt = _runtime_with(client=client)

    tool = rt.tools.get("web_firecrawl")
    out = tool.handler("https://example.com/page")
    assert "web_fetch" in out


def test_tool_rejects_non_http_url(monkeypatch):
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    rt = _runtime_with(client=_mock_client({"success": True, "data": {"markdown": "x"}}))
    tool = rt.tools.get("web_firecrawl")
    with pytest.raises(ValueError):
        tool.handler("not-a-url")


# --------------------------------------------------- 自动注入 web_fetch 降级链

def test_plugin_injects_cloud_scrape_into_web_fetch(monkeypatch):
    """配了 key 装载插件后，web_fetch 的云端兜底被注入（firecrawl「用得多」的关键）。"""
    from dsh_mini.plugins.web_fetch import firecrawl_available

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    assert not firecrawl_available()
    rt = _runtime_with(client=_mock_client({"success": True, "data": {"markdown": "云端正文"}}))
    assert firecrawl_available()
    rt.dispose()
    assert not firecrawl_available()


def test_plugin_without_key_leaves_web_fetch_untouched(monkeypatch):
    """没配 key 时完全不注入，web_fetch 维持原有行为。"""
    from dsh_mini.plugins.web_fetch import firecrawl_available

    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    _runtime_with()
    assert not firecrawl_available()


def test_fetch_page_uses_cloud_after_local_failure(monkeypatch):
    """本地抓 403 + 渲染兜底也失败 → 自动走 Firecrawl 云端拿到正文，而不是退到搜索摘要。"""
    import dsh_mini.plugins.web_fetch as wf

    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-test")
    # 渲染兜底会真的启动无头浏览器联网，测试里让它失败，专注验证云端这一层。
    monkeypatch.setattr(wf, "_render_fallback", lambda url, via: "")

    def local_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="blocked", request=request)

    local = httpx.Client(transport=httpx.MockTransport(local_handler))
    cloud = _mock_client({"success": True, "data": {"markdown": "云端抓到的原文正文 123"}})
    rt = _runtime_with(client=cloud)

    out = wf.fetch_page(local, "https://example.com/forbes-article", max_chars=6000, via="上市开支")
    assert "Firecrawl 云端抓取" in out
    assert "云端抓到的原文正文 123" in out
    assert "搜索摘要" not in out
    rt.dispose()


def test_fetch_page_cloud_failure_falls_back_to_search():
    """云端也失败时，仍退回原有搜索摘要降级，不影响主链路。"""
    from dsh_mini.plugins.web_fetch import fetch_page, set_firecrawl_scrape

    def local_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="blocked", request=request)

    local = httpx.Client(transport=httpx.MockTransport(local_handler))
    # 云端注入一个永远失败的函数
    set_firecrawl_scrape(lambda url, chars, via: "")
    try:
        out = fetch_page(local, "https://example.com/x", max_chars=6000, via="")
        assert "Firecrawl 云端抓取" not in out
    finally:
        set_firecrawl_scrape(None)


def test_browser_error_page_is_not_treated_as_content(monkeypatch):
    """无头浏览器返回「网络错误页」时不能当成正文，必须继续走 Firecrawl 云端。

    真实故障：render_page 把 Chrome/Edge 的 ERR_CONNECTION_TIMED_OUT 错误页判成 ok，
    DOM 文本字数又够，fetch_page 就 `if rendered: return` 提前返回 —— 云端兜底
    永远轮不到，火爬形同没接。
    """
    import dsh_mini.plugins.render as render
    import dsh_mini.plugins.web_fetch as wf

    error_page = (
        "嗯… 无法访问此页面 en.wiktionary.org 响应时间太长 "
        "请尝试： 检查连接 检查代理和防火墙 ERR_CONNECTION_TIMED_OUT 刷新 Microsoft Edge"
    )
    # 让底层渲染器返回「ok=True 但内容是网络错误页」——正是真实故障形态
    monkeypatch.setattr(render, "render_page",
                        lambda url, wait_ms=2500: render.RenderResult(text=error_page, ok=True))
    wf.set_firecrawl_scrape(lambda url, chars, via: "[Firecrawl 云端抓取] 云端拿到的原文 12345")

    def local_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="blocked", request=request)

    local = httpx.Client(transport=httpx.MockTransport(local_handler))
    out = wf.fetch_page(local, "https://en.wiktionary.org/wiki/foo", max_chars=6000, via="")

    assert "Firecrawl 云端抓取" in out
    assert "云端拿到的原文 12345" in out
    assert "ERR_CONNECTION_TIMED_OUT" not in out
    assert "无法访问此页面" not in out

"""web_images 插件测试（全程不联网：fixture + httpx.MockTransport）。"""

from __future__ import annotations

import httpx
import pytest

from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG, web_images as web_images_module
from dsh_mini.plugins.query_plan import clean_query, detect_intent, plan_queries
from dsh_mini.plugins.web_images import (
    ImageHit,
    download_images,
    extract_images,
    format_hits,
    parse_baidu_images,
    parse_bing_images,
    parse_so_images,
    search_images,
)
from dsh_mini.presets import Preset, get_preset

# 百度 acjson 实测结构：replaceUrl[0].ObjURL 才是明文原图，objURL 是 ippr_ 密文
BAIDU_JSON = (
    '{"data":['
    '{"fromPageTitleEnc":"<em>闪身步</em>表情包",'
    '"replaceUrl":[{"ObjURL":"https://pic.example/step.gif","FromURL":"https://news.example/a"}],'
    '"middleURL":"https://img.example/mid1.jpg","width":"400","height":"300",'
    '"is_gif":1,"type":"gif"},'
    '{"fromPageTitleEnc":"闪身步 静态封面",'
    '"replaceUrl":[{"ObjURL":"https://pic.example/cover.jpg"}],'
    '"middleURL":"https://img.example/mid2.jpg","width":"800","height":"600","type":"jpg"},'
    '{"fromPageTitleEnc":"闪身步 同一张图",'
    '"replaceUrl":[{"ObjURL":"https://pic.example/step.gif?w=99"}],'
    '"middleURL":"https://img.example/mid3.jpg","width":"400","height":"300","type":"gif"}'
    ']}'
)

# objURL 只有密文、没有 replaceUrl 的条目：必须退回 middleURL 代理图
BAIDU_ENCRYPTED_JSON = (
    '{"data":[{"fromPageTitleEnc":"只有密文",'
    '"thumbURL":"https://img.example/thumb.jpg","middleURL":"https://img.example/proxy.jpg",'
    '"objURL":"ippr_0a1b2c3d","width":"300","height":"200"}]}'
)

BING_HTML = """
<html><body>
  <a class="iusc" m='{"murl":"https://pic.example/bing.gif","purl":"https://site.example/post",
      "turl":"https://t.example/thumb.jpg","t":"闪身步 动图 演示"}'></a>
  <a class="iusc" m='{"murl":"","t":"空地址"}'>丢弃</a>
</body></html>
"""

SO_JSON = (
    '{"list":[{"title":"闪身步 动图 合集","img":"https://pic.example/so.gif",'
    '"thumb":"https://t.example/so_thumb.jpg","link":"https://so.example/p",'
    '"width":"500","height":"400","imgtype":"gif"}]}'
)

PAGE_HTML = """
<html><head>
  <meta property="og:image" content="/static/og.jpg">
  <link rel="image_src" href="https://cdn.example/src.png">
</head><body>
  <img src="data:image/gif;base64,R0lGOD">
  <img src="/static/a.jpg">
  <img data-src="https://cdn.example/lazy.jpg">
  <img srcset="https://cdn.example/small.jpg 1x, https://cdn.example/big.jpg 2x">
  <img src="https://cdn.example/icon-32.png">
  <img src="https://cdn.example/logo.svg">
  <div style="background-image:url('https://cdn.example/bg.jpg')"></div>
</body></html>
"""


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def route_html(pages: dict[str, str], fallback: str = "") -> "callable":
    """按 host 返回固定响应，未命中时返回 fallback。"""

    def handler(request: httpx.Request) -> httpx.Response:
        body = pages.get(request.url.host)
        if body is None:
            if not fallback:
                return httpx.Response(404, text="not found")
            body = fallback
        content_type = "application/json" if body.strip().startswith(("{", "[")) else "text/html"
        return httpx.Response(200, text=body, headers={"content-type": content_type})

    return handler


# --------------------------------------------------------------------- 查询改写
def test_clean_query_keeps_version_dot_and_drops_colloquial_shell():
    cleaned = clean_query("workbuddy 1000 积分对应 ds v4.1 flash 多少 token")

    assert "v4.1" in cleaned  # 版本号里的点不能被当标点拆成 "v4 1"
    assert "v4 1" not in cleaned
    assert "对应" in cleaned


def test_detect_intent_and_plan_for_gif_question():
    raw = "奶娃闪身步gif图片链接"
    plan = plan_queries(raw)

    assert detect_intent(raw) == "gif"
    # gif 意图词不能留在关键词里（百度对"xxx gif"只回 1 条）
    assert plan.cleaned == "奶娃闪身步"
    assert plan.queries[0] == "奶娃闪身步 表情包"
    assert "奶娃闪身步 动图" in plan.queries
    assert any(query.endswith("gif") for query in plan.queries)


def test_plan_uses_natural_sentence_for_fact_intent():
    plan = plan_queries("高市早苗是不是在 APEC 期间和各国领导谈笑风生")

    assert plan.intent == "fact"
    assert "高市早苗" in plan.cleaned and "APEC" in plan.cleaned
    assert plan.want == "any"


def test_clean_query_drops_leftover_measure_word():
    # 「给我个链接」整段删掉后不能只剩一个「个」当关键词
    cleaned = clean_query("奶娃闪身步的 gif 给我个链接")

    assert cleaned == "奶娃闪身步 gif"
    assert "个" not in cleaned.split()


def test_plan_does_not_repeat_suffix_already_in_keywords():
    plan = plan_queries("科比 冰红茶 梗图")

    # 主干里已经有「梗图」，不能再拼一次成「梗图 梗图」
    assert not any(query.endswith("梗图 梗图") for query in plan.queries)
    assert plan.queries[0] == "科比 冰红茶 梗图"

# ------------------------------------------------------------------------- 解析
def test_parse_baidu_prefers_plain_objurl_and_marks_gif():
    hits = parse_baidu_images(BAIDU_JSON)

    assert len(hits) == 3
    first = hits[0]
    assert first.image_url == "https://pic.example/step.gif"  # 取 replaceUrl 明文，不用 ippr 密文
    assert first.title == "闪身步表情包"  # <em> 高亮标签被清掉
    assert first.gif is True
    assert first.thumb_url == "https://img.example/mid1.jpg"
    assert (first.width, first.height) == (400, 300)
    assert hits[1].gif is False


def test_parse_baidu_falls_back_to_proxy_url_when_objurl_encrypted():
    hits = parse_baidu_images(BAIDU_ENCRYPTED_JSON)

    assert hits[0].image_url == "https://img.example/proxy.jpg"


def test_parse_bing_reads_iusc_meta_and_skips_empty():
    hits = parse_bing_images(BING_HTML)

    assert [hit.image_url for hit in hits] == ["https://pic.example/bing.gif"]
    assert hits[0].title == "闪身步 动图 演示"
    assert hits[0].page_url == "https://site.example/post"
    assert hits[0].gif is True


def test_parse_so_reads_list_and_imgtype():
    hits = parse_so_images(SO_JSON)

    assert hits[0].image_url == "https://pic.example/so.gif"
    assert hits[0].backend == "so360"
    assert hits[0].gif is True


def test_extract_images_covers_lazy_attrs_and_background():
    images = extract_images(PAGE_HTML, "https://news.example/post")

    assert "https://news.example/static/og.jpg" in images  # 相对路径按 base 补全
    assert "https://cdn.example/lazy.jpg" in images  # data-src 懒加载
    assert "https://cdn.example/small.jpg" in images  # srcset 取第一张
    assert "https://cdn.example/bg.jpg" in images  # 背景图


def test_extract_images_skips_data_uri_icon_and_svg():
    images = extract_images(PAGE_HTML, "https://news.example/post")

    assert not any(url.startswith("data:") for url in images)
    assert not any("icon-32" in url for url in images)
    assert not any(url.endswith(".svg") for url in images)




# ---------------------------------------------------------------- 多后端合并检索
def test_search_images_merges_backends_and_dedupes():
    client = make_client(
        route_html(
            {
                "image.baidu.com": BAIDU_JSON,
                "image.so.com": SO_JSON,
                "cn.bing.com": BING_HTML,
            }
        )
    )

    plan, hits, backends, errors = search_images(client, "闪身步 表情包", limit=5)

    assert errors == []
    assert backends[:2] == ["baidu", "so360"]
    urls = [hit.image_url for hit in hits]
    assert len(urls) == len(set(urls))  # ?w=99 这类同图不同参已去重
    assert all(hit.score > 0 for hit in hits)


def test_search_images_keeps_only_gifs_when_gif_is_wanted():
    client = make_client(
        route_html(
            {
                "image.baidu.com": BAIDU_JSON,
                "image.so.com": SO_JSON,
                "cn.bing.com": BING_HTML,
            }
        )
    )

    plan, hits, _, _ = search_images(client, "闪身步gif", limit=5, want="gif")

    assert plan.want == "gif"
    assert hits and all(hit.gif for hit in hits)


def test_search_images_sends_cleaned_word_to_baidu():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "image.baidu.com":
            seen.append(request.url.params.get("word", ""))
        return httpx.Response(200, text=BAIDU_JSON, headers={"content-type": "application/json"})

    search_images(make_client(handler), "闪身步gif图片链接", limit=2)

    assert seen[0] == "闪身步 表情包"  # "gif / 图片"这些意图词不进关键词
    assert "gif" not in seen[0]


def test_search_images_survives_one_backend_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "image.baidu.com":
            return httpx.Response(200, text=BAIDU_JSON, headers={"content-type": "application/json"})
        raise httpx.ConnectError("后端挂了", request=request)

    plan, hits, backends, errors = search_images(make_client(handler), "闪身步 表情包", limit=2)

    assert hits
    assert backends == ["baidu"]
    assert any("ConnectError" in error for error in errors)
    assert "部分后端失败" in format_hits(plan, hits, backends, (), errors)


def test_search_images_reports_empty_result():
    client = make_client(
        lambda request: httpx.Response(
            200, text='{"data":[]}', headers={"content-type": "application/json"}
        )
    )

    plan, hits, _, _ = search_images(client, "完全不存在的词", limit=3)

    assert hits == []
    assert "没有取到图片结果" in format_hits(plan, hits, [], ())


# ---------------------------------------------------------------------- 下载
def test_download_images_writes_bytes_with_real_extension(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"GIF89a-fake", headers={"content-type": "image/gif"})

    saved, errors = download_images(make_client(handler), [ImageHit("梗图", "https://pic.example/a.gif")], tmp_path)

    assert errors == []
    path = saved[0][1]
    assert path.endswith("01.gif")
    assert (tmp_path / "01.gif").read_bytes() == b"GIF89a-fake"


def test_download_images_skips_oversize_file(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x" * 4096, headers={"content-type": "image/jpeg"})

    saved, errors = download_images(
        make_client(handler), [ImageHit("大图", "https://pic.example/big.jpg")], tmp_path, max_bytes=1024
    )

    assert saved == []
    assert "跳过" in errors[0]
    assert list(tmp_path.iterdir()) == []


# ---------------------------------------------------------------- 插件 / 预设装配
def _patch_transport(monkeypatch, handler) -> None:
    """把模块里的 httpx 换成"带 MockTransport 的 httpx"，插件内部自建 client 也能拦到。"""

    class Shim:
        Timeout = httpx.Timeout

        def Client(self, **kwargs):  # noqa: N802 - 模仿 httpx.Client 签名
            return httpx.Client(
                transport=httpx.MockTransport(handler), headers=kwargs.get("headers")
            )

    monkeypatch.setattr(web_images_module, "httpx", Shim())


def test_web_images_tool_returns_links_and_downloads(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "image.baidu.com":
            return httpx.Response(200, text=BAIDU_JSON, headers={"content-type": "application/json"})
        if request.url.host == "pic.example":
            return httpx.Response(200, content=b"GIF89a-fake", headers={"content-type": "image/gif"})
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(
        Preset(
            name="img",
            description="图片工具",
            plugins=("builtin_tools", "web_images"),
            config={"web_images": {"limit": 2, "download_dir": str(tmp_path)}},
        )
    )

    result = runtime.tools.execute("web_images", {"query": "闪身步gif图片链接", "limit": 1})
    runtime.dispose()

    assert result.ok is True, result.content
    assert "原图: https://pic.example/step.gif" in result.content
    assert "已下载" in result.content
    assert sorted(path.name for path in tmp_path.iterdir()) == ["01.gif"]


def test_page_images_lists_images_of_given_page(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "news.example":
            return httpx.Response(
                200, text=PAGE_HTML, headers={"content-type": "text/html; charset=utf-8"}
            )
        return httpx.Response(404, text="not found")

    _patch_transport(monkeypatch, handler)
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(Preset(name="img", description="图片工具", plugins=("web_images",)))

    result = runtime.tools.execute("page_images", {"url": "https://news.example/post", "limit": 8})
    runtime.dispose()

    assert result.ok is True, result.content
    assert "第 1 张" in result.content
    assert "https://cdn.example/lazy.jpg" in result.content


def test_page_images_rejects_non_http_url(monkeypatch):
    _patch_transport(monkeypatch, lambda request: httpx.Response(200, text=PAGE_HTML))
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load_preset(Preset(name="img", description="图片工具", plugins=("web_images",)))

    result = runtime.tools.execute("page_images", {"url": "file:///etc/passwd"})
    runtime.dispose()

    assert result.ok is False
    assert "http" in result.content


def test_presets_ship_image_search_by_default():
    for name in ("web", "research", "media"):
        assert "web_images" in get_preset(name).plugins, f"预设 {name} 缺少图片检索能力"

    media = get_preset("media")
    assert media.config_for("web_images")["limit"] == 12
    assert media.config_for("web_images")["download_dir"] == "downloads/images"


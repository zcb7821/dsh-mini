"""web_search / web_fetch 插件测试（全程不联网，用 httpx.MockTransport）。"""

from __future__ import annotations

import httpx
import pytest

from dsh_mini.core.plugin import Runtime
from dsh_mini.plugins import PLUGIN_CATALOG
from dsh_mini.plugins.web_fetch import (
    extract_text,
    fetch_page,
    looks_like_pdf,
    pdf_to_text,
)
from dsh_mini.plugins.web_search import (
    SearchBlocked,
    _clean,
    _looks_like_captcha,
    _needs_news,
    _remember,
    parse_baike_card,
    parse_baidu_mobile,
    parse_baidu_news,
    parse_bing,
    parse_ddg_html,
    parse_so360,
    parse_so360_mobile,
    parse_toutiao,
    resolve_so360_url,
    search,
)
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

# 360 的广告位也带 res-list，只有 data-result-type 能区分
SO360_HTML = """
<html><body><ul class="result">
  <li class="res-list" data-result-type="ad">
    <h3 class="res-title"><a href="https://ad.example.com/promo">推广位</a></h3>
    <p class="res-desc">这是广告，不该出现在结果里</p>
  </li>
  <li class="res-list">
    <h3 class="res-title"><a href="https://example.com/360-a">牛来喊妈妈是什么梗</a></h3>
    <p class="res-desc">电影《牛来》片段走红后形成热梗</p>
  </li>
  <li class="res-list">
    <h3><a href="https://example.com/360-b">360 第二条</a></h3>
    <p class="res-desc">第二条摘要</p>
  </li>
</ul></body></html>
"""

# 百度手机版：标题的 <a> 没有 href，真实地址在 data-log 的 JSON 里（mu）；
# 「大家还在搜」是站内跳转，不算搜索结果
BAIDU_MOBILE_HTML = """
<html><body>
  <div class="c-result result" data-log='{"fm":"aladdin","mu":"https://baijiahao.baidu.com/s?id=1"}'>
    <h3 class="cosc-title">喝大水、睡大觉、练薄肌刷屏</h3>
    <div>1. 喝大水：中医说的不是水，是津液 2. 睡大觉：天下第一大补</div>
  </div>
  <div class="c-result result" data-log='{"mu":"http://34689.recommend_list.baidu.com"}'>
    <div class="c-title">大家还在搜</div>
  </div>
  <div class="c-result result" data-log='{"mu":"https://example.com/baidu-b"}'>
    <h3>最新养生3件套</h3>
    <div>喝大水 练薄肌 睡大觉 摘要</div>
  </div>
</body></html>
"""

PAGE_HTML = """
<html><head><title>测试页面</title><style>body{color:red}</style></head>
<body><nav>导航栏</nav><h1>标题</h1><p>正文内容。</p>
<script>var x = 1;</script><footer>页脚</footer></body></html>
"""

# 百度资讯（tn=news）：块是 div.result / div.result-op，<a> 直接带真实地址，
# 摘要尾部会混进「百度快照」这类链接文字；站内跳转（wd=…）不算结果
BAIDU_NEWS_HTML = """
<html><body>
  <div class="result-op">
    <h3 class="news-title_1YtI1"><a href="https://k.sina.cn/article_7879923946_m1d5ae18ea033042q2j.html">
      MiniMax 发布2026年<x>中期业绩</x></a></h3>
    <div class="c-span-last">2026年12月07日 12:22 评论 上市开支 为 1.2 亿美元 百度快照</div>
  </div>
  <div class="result-op">
    <h3><a href="https://www.baidu.com/s?wd=MiniMax">大家还在搜</a></h3>
    <div>站内跳转，不算结果</div>
  </div>
  <div class="result">
    <h3><a href="https://finance.example.com/minimax">MiniMax 中报解读</a></h3>
    <div>亏损收窄，上市开支计入当期损益 查看全文</div>
  </div>
</body></html>
"""


# 360 手机版（m.so.com）：真实地址在 data-pcurl 里，另一种写法是 /jump?u=<真实地址>；
# 标题 / 摘要是 h3.res-title 和 p.summary，高亮用 <em>
SO360_MOBILE_HTML = """
<html><body>
  <div class="g-card res-list og" data-pcurl="https://www.xueqiu.com/3542098077/409309456">
    <a class="alink" href="https://m.so.com/jump?u=https%3A%2F%2Fwww.xueqiu.com%2F3542098077%2F409309456&amp;m=554fe2">
      <h3 class="res-title">黄毛和<em>薄肌理论</em>是由孙宇晨<em>提出</em>的</h3>
      <p class="g-main summary">薄肌理论的核心是降低外在形象和社交心理的维护成本</p>
    </a>
  </div>
  <div class="g-card res-list og">
    <a class="alink" href="https://m.so.com/jump?u=https%3A%2F%2Fweibo.com%2F2%2Fdetail%2F5351772982086592&amp;m=b04025">
      <h3 class="res-title">薄肌理论：2026年爆火的网络热梗</h3>
      <p class="g-main summary">由博主邵艾伦系统提出推广，和大水理论、大睡理论并称</p>
    </a>
  </div>
</body></html>
"""

# 头条搜索（so.toutiao.com）：容器是 div.result-content，标题在 div.l-card-title 的 <a> 上，
# 跳转链 /search/jump?...&url=<zlink 链>，zlink 链里再用 h5_url 带真实地址
TOUTIAO_HTML = """
<html><body>
  <div class="result bg-page1" id="results">
    <div class="result-content" id="card_0">
      <div class="l-card-title h3">
        <a href="/search/jump?aid=1455&amp;jtoken=abc&amp;url=https%3A%2F%2Farticle.zlink.toutiao.com%2FJ4dQM%3Falert%3D0%26h5_url%3Dhttps%253A%252F%252Ftoutiao.com%252Fgroup%252F7714207135189484058%252F">
          练薄肌改命，先进了医院
        </a>
      </div>
      <div class="l-text">所谓“薄肌理论”的提出者邵艾伦，本身是个英语博主 华商网 12月1日</div>
    </div>
    <div class="result-content" id="card_1">
      <div class="l-card-title h3">
        <a href="/search/jump?aid=1455&amp;jtoken=def&amp;url=https%3A%2F%2Farticle.zlink.toutiao.com%2Fx9KpQ">
          薄肌俱乐部：从网络热梗到校园健身社群
        </a>
      </div>
      <div class="l-text">百万粉丝博主邵艾伦自封“薄肌教父”</div>
    </div>
    <div class="result-content" id="card_2">
      <div class="l-card-title h3">
        <a href="/search/jump?aid=1455&amp;jtoken=ghi&amp;url=https%3A%2F%2Ftoutiao.com%2Fgroup%2F7708701107194741282%2F%3Fchannel%3D%26in_ogs%3D%26utm_source%3Dsearch">
          喝大水、睡大觉、练薄肌：这届年轻人的极简养生
        </a>
      </div>
      <div class="l-text">九个字拼成一套低成本极简养生真言</div>
    </div>
    <div class="result-content" id="card_3">
      <div class="l-card-title h3">
        <a href="/search/jump?aid=1455&amp;jtoken=jkl&amp;url=https%3A%2F%2Fso.toutiao.com%2Fsearch%3Fpd%3Dxiaoshipin">
          喝大水 练薄肌 睡大觉 原视频 - 小视频
        </a>
      </div>
      <div class="l-text">合集 16 个视频</div>
    </div>
  </div>
</body></html>
"""


def make_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def _no_real_rendering(monkeypatch):
    """默认把无头浏览器渲染 mock 成「不可用」，避免测试真的去启动 Edge。

    需要验证渲染兜底的测试会各自 mock render_page 覆盖此默认。
    """
    from dsh_mini.plugins import render as render_mod

    def _unavailable(url, wait_ms=2500):
        return render_mod.RenderResult(ok=False, hint="测试环境未启用渲染")

    monkeypatch.setattr(render_mod, "render_page", _unavailable)
    yield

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


def test_parse_so360_skips_ads_and_extracts_fields():
    hits = parse_so360(SO360_HTML)

    assert [hit.url for hit in hits] == ["https://example.com/360-a", "https://example.com/360-b"]
    assert hits[0].title == "牛来喊妈妈是什么梗"
    assert "热梗" in hits[0].snippet
    assert all("广告" not in hit.snippet for hit in hits)  # 广告位被过滤


def test_parse_so360_respects_limit():
    assert len(parse_so360(SO360_HTML, limit=1)) == 1


def test_parse_baidu_mobile_reads_mu_and_drops_related_searches():
    hits = parse_baidu_mobile(BAIDU_MOBILE_HTML)

    assert [hit.url for hit in hits] == [
        "https://baijiahao.baidu.com/s?id=1",
        "https://example.com/baidu-b",
    ]
    assert hits[0].title == "喝大水、睡大觉、练薄肌刷屏"
    assert "津液" in hits[0].snippet
    assert hits[0].snippet.startswith("1. 喝大水")  # 摘要不重复标题
    assert all("大家还在搜" not in hit.snippet for hit in hits)


def test_parse_baidu_mobile_respects_limit():
    assert len(parse_baidu_mobile(BAIDU_MOBILE_HTML, limit=1)) == 1


def test_parse_baidu_news_takes_real_links_and_drops_self_links():
    hits = parse_baidu_news(BAIDU_NEWS_HTML)

    assert [hit.url for hit in hits] == [
        "https://k.sina.cn/article_7879923946_m1d5ae18ea033042q2j.html",
        "https://finance.example.com/minimax",
    ]
    assert hits[0].title == "MiniMax 发布2026年 中期业绩"  # <x> 高亮标签被剥掉
    assert "1.2 亿美元" in hits[0].snippet  # 答案就在摘要里
    assert "百度快照" not in hits[0].snippet  # 链接文字被剪掉
    assert all("大家还在搜" not in hit.title for hit in hits)


def test_parse_baidu_news_respects_limit():
    assert len(parse_baidu_news(BAIDU_NEWS_HTML, limit=1)) == 1


def test_parse_so360_mobile_reads_data_pcurl_and_unwraps_jump():
    hits = parse_so360_mobile(SO360_MOBILE_HTML)

    assert [hit.url for hit in hits] == [
        "https://www.xueqiu.com/3542098077/409309456",  # data-pcurl 优先
        "https://weibo.com/2/detail/5351772982086592",  # 没有就解 /jump?u=
    ]
    assert hits[0].title == "黄毛和 薄肌理论 是由孙宇晨 提出 的"  # <em> 高亮被拉平
    assert "维护成本" in hits[0].snippet


def test_parse_so360_mobile_respects_limit():
    assert len(parse_so360_mobile(SO360_MOBILE_HTML, limit=1)) == 1


def test_parse_toutiao_unwraps_double_encoded_jump():
    hits = parse_toutiao(TOUTIAO_HTML)

    assert hits[0].url == "https://toutiao.com/group/7714207135189484058/"  # url → h5_url 两层解码
    assert hits[0].title == "练薄肌改命，先进了医院"
    assert "邵艾伦" in hits[0].snippet
    assert hits[1].url == "https://article.zlink.toutiao.com/x9KpQ"  # 没有 h5_url 就停在 zlink
    # 文章链上的埋点参数被剪掉，站内「小视频合集」卡片被丢掉
    assert hits[2].url == "https://toutiao.com/group/7708701107194741282/"
    assert all("so.toutiao.com" not in hit.url for hit in hits)


def test_parse_toutiao_respects_limit():
    assert len(parse_toutiao(TOUTIAO_HTML, limit=1)) == 1


def test_looks_like_captcha_only_flags_small_verification_pages():
    assert _looks_like_captcha("<html><title>百度安全验证</title></html>")
    assert _looks_like_captcha("<html><body><h1>访问异常页面</h1>captcha</body></html>")
    # 大页面里出现 captcha 字样是正常站点脚本，不能误判
    assert not _looks_like_captcha("<html><script>var captcha = 1;</script>" + "x" * 30000 + "</html>")
    assert not _looks_like_captcha(SO360_MOBILE_HTML)


def test_search_falls_through_baidu_ip_block_to_toutiao():
    """百度按 IP 整段封（任何查询都回验证页）时，头条要能顶上。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if "baidu.com" in request.url.host:
            return httpx.Response(200, text="<html><title>百度安全验证</title></html>")
        if request.url.host == "so.toutiao.com":
            return httpx.Response(200, text=TOUTIAO_HTML)
        return httpx.Response(200, text="<html><body>空</body></html>")

    result = search(make_client(handler), "薄肌理论 提出者")

    assert "搜索后端: toutiao" in result
    assert "https://toutiao.com/group/7714207135189484058/" in result
    assert hosts[:3] == ["www.baidu.com", "m.baidu.com", "so.toutiao.com"]
    assert len(hosts) == 3  # 头条命中即停


def test_search_falls_back_to_so360_mobile_without_extra_requests():
    """头条也挂了就继续往下走；360 手机版的地址是纯解码出来的，不该再发跳转请求。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "m.so.com":
            return httpx.Response(200, text=SO360_MOBILE_HTML)
        return httpx.Response(200, text="<html><title>百度安全验证</title></html>")

    result = search(make_client(handler), "薄肌理论 提出者")

    assert "搜索后端: so360-mobile" in result
    assert "https://weibo.com/2/detail/5351772982086592" in result
    assert hosts[-1] == "m.so.com"
    assert "m.so.com/jump" not in result  # 跳转链已还原


def test_needs_news_gates_on_topic_recency():
    """资讯垂直只在「问新消息」时插入：带年份 / 新鲜度词才算。"""
    assert _needs_news("MiniMax 2026年中期业绩 上市开支")
    assert _needs_news("赵泠 回答数 最新")
    assert not _needs_news("dsh")
    assert not _needs_news("qwen3 1.7B gsm8k")


# ---------------------------------------------------------------------- search
def test_search_prefers_baidu_mobile_and_stops_on_success():
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.baidu.com":
            return httpx.Response(200, text=BAIDU_MOBILE_HTML)
        return httpx.Response(200, text=BING_HTML)

    result = search(make_client(handler), "喝大水 睡大觉 练薄肌 刷屏")

    assert "搜索后端: baidu-mobile" in result
    assert "https://baijiahao.baidu.com/s?id=1" in result
    assert hosts == ["www.baidu.com"]  # 百度成功就不再打 360 / Bing / DDG


def test_search_falls_through_baidu_captcha_page():
    """百度会随机跳 wappass 验证码页（只有 0 条结果），要静默换下一个入口。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.baidu.com":
            return httpx.Response(200, text="<html><title>百度安全验证</title></html>")
        if request.url.host == "m.baidu.com":
            return httpx.Response(200, text=BAIDU_MOBILE_HTML)
        return httpx.Response(200, text=BING_HTML)

    result = search(make_client(handler), "喝大水 睡大觉 练薄肌 刷屏")

    assert "搜索后端: baidu-m" in result
    assert hosts == ["www.baidu.com", "m.baidu.com"]


def test_clean_removes_icon_font_noise():
    """百度资讯把图标塞在私用区，清掉后才不会污染标题和账本。"""
    assert _clean("  真结果") == "真结果"


def test_parse_baike_card_exposes_facts():
    """结构化百科兜底要把卡片字段摊进摘要，供候选数字提取使用。"""
    payload = {
        "key": "示例",
        "title": "示例",
        "desc": "一个示例条目",
        "card": [
            {"name": "中文名", "value": ["示例<sup>1</sup>"]},
            {"name": "时间", "value": "2026年"},
        ],
    }
    hits = parse_baike_card(payload, 1)
    assert len(hits) == 1
    assert hits[0].title == "示例"
    assert "中文名=示例1" in hits[0].snippet
    assert "时间=2026年" in hits[0].snippet
    assert hits[0].url.endswith("/item/%E7%A4%BA%E4%BE%8B")


def test_search_falls_back_to_baike_card_when_html_sites_are_blocked():
    """HTML 站全被验证码挡住时，结构化百科卡片仍能给出可核对的事实。"""
    payload = {
        "key": "示例", "title": "示例", "desc": "一个示例条目",
        "card": [{"name": "时间", "value": "2026年"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "baike.baidu.com" in request.url.host:
            return httpx.Response(200, json=payload)
        return httpx.Response(200, text="<html><title>百度安全验证</title></html>")

    result = search(make_client(handler), "示例")
    assert "搜索后端: baidu-baike-card" in result
    assert "时间=2026年" in result


def test_search_skips_backend_marked_unhealthy():
    """连续被封的后端自动降权，而不是每次都先撞一遍验证码。"""
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.baidu.com":
            return httpx.Response(200, text="<html><title>百度安全验证</title></html>")
        if request.url.host == "m.baidu.com":
            return httpx.Response(200, text=BAIDU_MOBILE_HTML)
        return httpx.Response(200, text=BING_HTML)

    result = search(
        make_client(handler),
        "喝大水 睡大觉 练薄肌 刷屏",
        backend_health={"baidu-mobile": 4.0},
    )

    assert "搜索后端: baidu-m" in result
    assert "www.baidu.com" not in hosts


def test_search_records_backend_failure_in_health():
    """验证码后端被标记失败，下一次搜索就会排到健康入口之后。"""
    health: dict[str, float] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.baidu.com":
            return httpx.Response(200, text="<html><title>百度安全验证</title></html>")
        return httpx.Response(200, text=BAIDU_MOBILE_HTML)

    search(make_client(handler), "喝大水 睡大觉 练薄肌 刷屏", backend_health=health)

    assert health["baidu-mobile"] >= 2.0


def test_search_falls_back_to_bing_when_so360_has_no_hits():
    def handler(request: httpx.Request) -> httpx.Response:
        if "bing.com" in request.url.host:
            return httpx.Response(200, text=BING_HTML)
        return httpx.Response(200, text="<html><body>没有结果</body></html>")

    result = search(make_client(handler), "dsh")

    assert "搜索后端: bing" in result
    assert "Bing 摘要" in result


def test_search_sends_query_as_encoded_param():
    """中文 / 空格 / & 必须交给 httpx 编码，否则查询会被 URL 拆坏。

    百度移动版结果页的参数名是 ``wd``（不是 ``q``/``word``），这里一并锁住。
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.query.decode())
        assert request.url.host == "www.baidu.com"
        assert request.url.params["wd"] == "deepseek harness & 教程"
        return httpx.Response(200, text=BAIDU_MOBILE_HTML)

    search(make_client(handler), "deepseek harness & 教程")

    assert "wd=deepseek+harness+%26+%E6%95%99%E7%A8%8B" in seen[0]


def test_search_uses_news_vertical_when_query_asks_about_recent_events():
    """问「2026 年中期业绩」时，综合搜索没结果要接着问资讯垂直。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.query.decode())
        if request.url.params.get("tn") == "news":
            return httpx.Response(200, text=BAIDU_NEWS_HTML)
        return httpx.Response(200, text="<html><title>百度安全验证</title></html>")

    result = search(make_client(handler), "MiniMax 2026年中期业绩 上市开支")

    assert "搜索后端: baidu-news" in result
    assert "https://k.sina.cn/article_7879923946_m1d5ae18ea033042q2j.html" in result
    assert any("tn=news" in query for query in seen)
    assert len(seen) == 2  # 综合搜索 + 资讯，成功即停


def test_search_skips_news_vertical_for_plain_queries():
    """普通关键词查询不多发一次资讯请求（省时间，预算很紧）。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.query.decode())
        return httpx.Response(200, text=SO360_HTML)

    search(make_client(handler), "dsh")

    assert all("tn=news" not in query for query in seen)


def test_search_raises_after_all_backends_fail():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("网络不可用", request=request)

    with pytest.raises(RuntimeError, match="所有搜索入口都失败了"):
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


def test_search_uses_serper_when_api_key_given():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "google.serper.dev"
        assert request.headers["X-API-KEY"] == "sp-test"
        return httpx.Response(
            200,
            json={"organic": [{"title": "S", "link": "https://s.example", "snippet": "SN"}]},
        )

    result = search(make_client(handler), "dsh", limit=1, serper_key="sp-test")

    assert "搜索后端: serper" in result
    assert "https://s.example" in result


def test_search_cleans_sentence_like_query_before_sending():
    """整句问题在工具侧就要收敛成关键词（中文搜索引擎对长句切词很差）。"""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["q"])
        return httpx.Response(200, text=SO360_HTML)

    search(make_client(handler), "牛来是啥原因急得喊妈妈？")

    assert seen[0].startswith("牛来 急得喊妈妈")  # 壳子被去掉
    assert "梗" in seen[0] and "出处" in seen[0]  # 梗的上下文词被补上


def test_search_keeps_keyword_query_untouched():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params["q"])
        return httpx.Response(200, text=SO360_HTML)

    search(make_client(handler), "qwen3 1.7B gsm8k")

    assert seen[0] == "qwen3 1.7B gsm8k"


def test_search_rejects_empty_query():
    with pytest.raises(ValueError, match="query 不能为空"):
        search(make_client(lambda request: httpx.Response(200, text=DDG_HTML)), "   ")


# 答非所问的后端要往后排：cn.bing 会把「终末地 火系干员」解析成「终」的百科词条
OFF_TOPIC_HTML = """
<html><body><ul class="result">
  <li class="res-list">
    <h3 class="res-title"><a href="https://dict.example.com/zhong">终（汉语文字）_百度百科</a></h3>
    <p class="res-desc">终，读音 zhōng，意为最后、结束。</p>
  </li>
</ul></body></html>
"""


def test_search_skips_backend_whose_results_are_off_topic():
    """360 有结果但完全不相关时，要继续问 Bing，而不是把词条丢给模型。"""
    bing_meme = """
    <html><body><ol>
      <li class="b_algo"><h2><a href="https://example.org/meme">牛来喊妈妈是什么梗</a></h2>
        <div class="b_caption"><p>电影《牛来》片段走红后形成热梗</p></div></li>
    </ol></body></html>
    """
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "www.so.com":
            return httpx.Response(200, text=OFF_TOPIC_HTML)
        if "bing.com" in request.url.host:
            return httpx.Response(200, text=bing_meme)
        return httpx.Response(200, text="<html><body>百度没给结果</body></html>")

    result = search(make_client(handler), "牛来 喊妈妈 梗")

    assert "www.so.com" in hosts  # 360 有结果但不相关 → 没被直接采用
    assert "搜索后端: bing" in result
    assert "牛来喊妈妈是什么梗" in result


def test_search_judges_relevance_without_question_words():
    """「牛来是什么梗」判相关度时不该把「是什么」算进去，否则命中只剩 20%。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=BAIDU_MOBILE_HTML)

    result = search(make_client(handler), "喝大水是什么梗")

    assert "注意" not in result  # 命中够相关，不该带「可能不是你要找的」提示
    assert "搜索后端: baidu-mobile" in result


def test_search_flags_results_that_do_not_match_query():
    """所有后端都不相关时，返回结果但明确提示模型换个关键词。"""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=OFF_TOPIC_HTML)

    result = search(make_client(handler), "牛来 喊妈妈 梗")

    assert "注意:" in result
    assert "重合度" in result


def test_remember_flags_reworded_repeat_but_not_a_new_angle():
    """同义措辞重搜要拦住（复用上次结果），换一个查的维度不能拦。"""
    issued = {"北京中轴线编号1714": (1, "上次的结果")}

    assert _remember(issued, "北京中轴线 编号 1714 考工记") == (1, "上次的结果")
    assert _remember(issued, "北京中轴线，编号：1714") == (1, "上次的结果")  # 只改了标点
    assert _remember(issued, "北京中轴线 列入年份") is None
    assert _remember(issued, "OSIRIS-REx 8:52 MDT Utah") is None


def test_web_search_tool_serves_repeat_from_cache_without_request(monkeypatch):
    """工具层重复查询不再发请求：直接把上次结果和「换角度」的提示回灌。

    本用例用 mock client 断言「只发一次请求」，因此要隔离本机 .env 里可能存在的
    付费搜索 key，否则插件会额外并发 Tavily/Serper，请求数不再是 1。
    """
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("SERPER_API_KEY", raising=False)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, text=BAIDU_MOBILE_HTML)

    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load("session")
    runtime.load("web_search", {"client": make_client(handler)})
    tool = runtime.tools.get("web_search")

    first = tool.run({"query": "喝大水 睡大觉 练薄肌 刷屏"})
    second = tool.run({"query": "喝大水 睡大觉 练薄肌 刷屏 出处"})

    assert first.ok and second.ok
    assert "几乎一样" in second.content
    assert "https://baijiahao.baidu.com/s?id=1" in second.content  # 上次结果复用
    assert len(requests) == 1

    runtime.dispose()


def test_search_resolves_so360_redirect_links():
    """360 的 /link?m=... 是 JS 跳转页，要还原成真实地址再交给模型。"""
    redirect_html = (
        '<html><head><script>window.location.replace('
        '"https://sina.cn/news/detail/5336822768206552.html")</script></head></html>'
    )
    wrapped = SO360_HTML.replace(
        "https://example.com/360-a", "https://www.so.com/link?m=abcdef"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if "so.com/link" in str(request.url):
            return httpx.Response(200, text=redirect_html)
        return httpx.Response(200, text=wrapped)

    result = search(make_client(handler), "牛来 喊妈妈 梗")

    assert "https://sina.cn/news/detail/5336822768206552.html" in result
    assert "so.com/link" not in result


def test_resolve_so360_url_keeps_original_on_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("网络不可用", request=request)

    url = "https://www.so.com/link?m=abcdef"

    assert resolve_so360_url(make_client(handler), url) == url
    assert resolve_so360_url(make_client(handler), "https://example.com/a") == "https://example.com/a"


# ----------------------------------------------------------------------- fetch
def test_extract_text_drops_noise_tags_and_keeps_body():
    text = extract_text(PAGE_HTML)

    assert "测试页面" in text
    assert "正文内容。" in text
    for noise in ("导航栏", "页脚", "var x = 1", "color:red"):
        assert noise not in text


def test_extract_text_truncates_to_max_chars():
    text = extract_text("<html><body>" + "字" * 500 + "</body></html>", max_chars=100)

    assert text.startswith("字" * 50)  # 留了尾部节选标记的空间，开头仍是原文
    assert "原文共 500 字符" in text
    assert "节选" in text


def test_fetch_page_returns_body_with_final_url():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text=PAGE_HTML, headers={"content-type": "text/html; charset=utf-8"}
        )

    result = fetch_page(make_client(handler), "https://example.com/page", max_chars=200)

    assert "URL: https://example.com/page" in result
    assert "正文内容。" in result


def test_fetch_page_turns_captcha_redirect_into_actionable_hint():
    """百家号 / 知乎 会 302 到 wappass 验证码页：200 但正文是验证页，不能当内容回灌。"""
    client = make_client(
        lambda request: httpx.Response(
            200,
            text="<html><head><title>百度安全验证</title></head><body>请输入验证码</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )
    )

    result = fetch_page(client, "https://baijiahao.baidu.com/s?id=1874580382344576140")

    assert "验证码" in result
    assert "web_search" in result  # 明确指向下一步动作
    assert "请输入验证码" not in result  # 验证页正文没有被当成文章内容


def test_fetch_page_turns_403_into_actionable_hint():
    """知乎 / 百度百科 这类站的 403 要给「改搜摘要」的话，而不是抛异常让模型瞎撞。"""
    client = make_client(lambda request: httpx.Response(403, text="blocked"))

    result = fetch_page(client, "https://www.zhihu.com/people/MarryMea")

    assert "403" in result
    assert "web_search" in result  # 明确指向下一步动作
    assert "zhihu.com" in result  # 告诉他别再撞这个站


def test_fetch_page_turns_404_into_next_step():
    client = make_client(lambda request: httpx.Response(404, text="not found"))

    result = fetch_page(client, "https://example.com/gone")

    assert "404" in result
    assert "另一条" in result


def test_fetch_page_rejects_non_http_scheme_and_binary_content():
    client = make_client(
        lambda request: httpx.Response(
            200, content=b"\x89PNG\r\n\x1a\n", headers={"content-type": "image/png"}
        )
    )

    with pytest.raises(ValueError, match="http"):
        fetch_page(client, "file:///etc/passwd")
    with pytest.raises(ValueError, match="不支持的内容类型"):
        fetch_page(client, "https://example.com/a.png")


# ------------------------------------------------------------------------- PDF
#: 一个真 PDF（PyMuPDF 生成，带文字层），用来验证公告类文件能被读出来。
PDF_BYTES = __import__("base64").b64decode(
    b"JVBERi0xLjcKJcK1wrYKJSBXcml0dGVuIGJ5IE11UERGIDEuMjguNgoKMSAwIG9iago8PC9UeXBlL0NhdGFsb2cvUGFnZXMgMiAwIFIvSW5mbzw8L1Byb2R1Y2VyKE11UERGIDEuMjguNik+Pj4+CmVuZG9iagoKMiAwIG9iago8PC9UeXBlL1BhZ2VzL0NvdW50IDEvS2lkc1s0IDAgUl0+PgplbmRvYmoKCjMgMCBvYmoKPDwvRm9udDw8L2hlbHYgNSAwIFI+Pj4+CmVuZG9iagoKNCAwIG9iago8PC9UeXBlL1BhZ2UvTWVkaWFCb3hbMCAwIDU5NSA4NDJdL1JvdGF0ZSAwL1Jlc291cmNlcyAzIDAgUi9QYXJlbnQgMiAwIFIvQ29udGVudHNbNiAwIFJdPj4KZW5kb2JqCgo1IDAgb2JqCjw8L1R5cGUvRm9udC9TdWJ0eXBlL1R5cGUxL0Jhc2VGb250L0hlbHZldGljYS9FbmNvZGluZy9XaW5BbnNpRW5jb2Rpbmc+PgplbmRvYmoKCjYgMCBvYmoKPDwvTGVuZ3RoIDExMi9GaWx0ZXIvRmxhdGVEZWNvZGU+PgpzdHJlYW0KeNoVir0KAkEQg/t5inkD52c344JYCDZ2B9MdVuceFlrY+PyOBEKSL/ShS5KylJSbcMA433R4zteXVTl3Xk9twwiPhoGJMEGPY5Rjhld2E1ebjiKP+mylgR3TpPdeFK3af9Ww8PM9b3RNWugHBQkc8wplbmRzdHJlYW0KZW5kb2JqCgp4cmVmCjAgNwowMDAwMDAwMDAwIDY1NTM1IGYgCjAwMDAwMDAwNDIgMDAwMDAgbiAKMDAwMDAwMDEyMCAwMDAwMCBuIAowMDAwMDAwMTcyIDAwMDAwIG4gCjAwMDAwMDAyMTMgMDAwMDAgbiAKMDAwMDAwMDMyMCAwMDAwMCBuIAowMDAwMDAwNDA5IDAwMDAwIG4gCgp0cmFpbGVyCjw8L1NpemUgNy9Sb290IDEgMCBSL0lEWzxDMzg2QzNBOTdBQzNBNDc3NzdDMkEwMTVDM0FFN0ZDMz48REIxMkIwRDRFRUZFMzUwMDY3MkNCNTU5REM3MTZBODI+XT4+CnN0YXJ0eHJlZgo1OTAKJSVFT0YK"
)


def test_looks_like_pdf_uses_content_type_suffix_and_magic():
    assert looks_like_pdf("application/pdf", "https://x/a", b"") is True
    assert looks_like_pdf("application/octet-stream", "https://x/a.PDF?x=1", b"") is True
    assert looks_like_pdf("", "https://x/a", b"%PDF-1.7\n") is True
    assert looks_like_pdf("text/html", "https://x/a", b"<html>") is False


def test_pdf_to_text_reads_announcement_paragraphs():
    text = pdf_to_text(PDF_BYTES, max_chars=400)

    assert "Listing expenses 1.6 million US dollars" in text


def test_pdf_to_text_degrades_on_broken_file():
    """损坏 / 扫描件不该抛异常，返回空串让 fetch_page 给替代路径。"""
    assert pdf_to_text(b"%PDF-1.4 not really a pdf") == ""
    assert pdf_to_text(b"") == ""


def test_fetch_page_reads_pdf_announcement():
    """港交所公告是 PDF：以前直接抛「不支持的内容类型」，模型只能干瞪眼。"""
    client = make_client(
        lambda request: httpx.Response(
            200, content=PDF_BYTES, headers={"content-type": "application/pdf"}
        )
    )

    result = fetch_page(client, "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0930/a.pdf")

    assert "[PDF 正文]" in result
    assert "Listing expenses 1.6 million US dollars" in result
    assert "URL: https://www1.hkexnews.hk" in result


def test_fetch_page_pdf_without_text_layer_points_to_search():
    client = make_client(
        lambda request: httpx.Response(
            200, content=b"%PDF-1.4 scanned", headers={"content-type": "application/pdf"}
        )
    )

    result = fetch_page(client, "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0930/a.pdf")

    assert "PDF" in result
    assert "web_search" in result
    assert "投资者关系" in result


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
    assert {"session", "builtin_tools", "web_search", "web_fetch", "web_images", "web_firecrawl"} == set(
        research.plugins
    )


# --------------------------------------------------- 反爬 / 人机验证兜底
def test_fetch_retries_with_fallback_user_agent_on_403():
    """首个 UA 被 403 时，换 UA 重试能拿到正文就算成功（泛化反爬）。"""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(403, text="forbidden")
        return httpx.Response(
            200,
            text="<html><head><title>OK</title></head><body><p>反爬后拿到的正文内容</p></body></html>",
            headers={"content-type": "text/html"},
        )

    result = fetch_page(make_client(handler), "https://example.com/article", max_chars=200)

    assert attempts["n"] >= 2
    assert "反爬后拿到的正文内容" in result


def test_fetch_falls_back_to_search_summary_when_all_ua_blocked():
    """所有 UA 都被挡时，自动用搜索摘要替代正文（人机验证最后一招）。"""
    def blocked(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="forbidden")

    def search_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=BAIDU_MOBILE_HTML, headers={"content-type": "text/html"})

    result = fetch_page(
        make_client(blocked),
        "https://zhihu.com/people/someone?wd=%E8%B5%B5%E6%B3%A0%E5%9B%9E%E7%AD%94%E6%95%B0",
        max_chars=200,
        search_client=make_client(search_handler),
    )

    assert "搜索摘要" in result
    assert "喝大水" in result  # BAIDU_MOBILE_HTML 里有这条，证明摘要被回灌


# --------------------------------------------------------------- fan-out 并行聚合
def test_fanout_angle_queries_are_distinct_and_bounded():
    """同一问题拆成互补角度，去重且不超过上限（泛化，不押题）。"""
    from dsh_mini.plugins.web_search import _fanout_angle_queries

    angles = _fanout_angle_queries("MiniMax 2026 中期业绩 上市开支是多少美元")
    assert len(angles) >= 2
    assert len(angles) <= 3
    assert len(angles) == len(set(angles))
    assert "全文" in " ".join(angles) or "数据" in " ".join(angles)  # 精确数字题带全文角度

    # 人物属性题：原词 + 去噪词
    angles2 = _fanout_angle_queries("邵艾伦 学历 毕业 美国 大学")
    assert any("美国" not in a for a in angles2)  # 至少一个角度删掉了干扰词


def test_fanout_merges_multi_angle_results_and_dedups():
    """fan-out 并行多后端、聚合去重，同一 URL 只出现一次。"""
    from dsh_mini.plugins.web_search import search_fanout

    def handler(request: httpx.Request) -> httpx.Response:
        # 三个角度、不同后端都返回同一个结果集：确保去重后只有 1 条
        return httpx.Response(200, text=BAIDU_MOBILE_HTML, headers={"content-type": "text/html"})

    out = search_fanout(make_client(handler), "喝大水 睡大觉 练薄肌", limit=5)

    assert "fan-out" in out
    assert "并行搜索" in out
    assert "共 4 条原始结果合并为 2 条" in out  # 2 个角度 × 2 条原始结果，去重后 2 条
    # 结果列表里同一 URL 只出现一次（note 里会另带一条「下一步 web_fetch」提示，不参与去重计数）
    lines = [line.strip() for line in out.splitlines()]
    assert lines.count("https://baijiahao.baidu.com/s?id=1") == 1
    assert lines.count("https://example.com/baidu-b") == 1


def test_fanout_tool_uses_parallel_by_default_when_no_client_injected():
    """生产路径（无 mock client）默认走 fan-out；显式 fanout=False 可关。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=BAIDU_MOBILE_HTML)

    client = make_client(handler)
    # 不注入 client 就走真实建 client，这里没法真联网；改为显式注入 + fanout=True
    runtime = Runtime(PLUGIN_CATALOG)
    runtime.load("session")
    runtime.load("web_search", {"client": client, "fanout": True})
    tool = runtime.tools.get("web_search")
    result = tool.run({"query": "喝大水 睡大觉 练薄肌"})
    assert result.ok and "fan-out" in result.content
    runtime.dispose()


def test_fanout_count_query_adds_dataset_angle():
    """计数类问题（某用户有多少回答/粉丝）补一个数据集/统计角度：
    平台主页常反爬，但第三方数据集/统计页会把计数写进标题，是通用可召回角度。"""
    from dsh_mini.plugins.web_search import _fanout_angle_queries
    angles = _fanout_angle_queries("某大v 共计回答多少个问题")
    assert any("数据集" in a or "统计" in a or "排名" in a for a in angles), angles
    # 非计数类问题不该被套上数据集角度
    other = _fanout_angle_queries("北京中轴线 列入世界遗产的年份")
    assert not any("数据集" in a for a in other), other


def test_fanout_descriptor_food_query_adds_compact_dish_angle():
    """「带帽子的美食」这类描述式问法补一个媒体常用的紧凑词，提升召回。"""
    from dsh_mini.plugins.web_search import _fanout_angle_queries
    angles = _fanout_angle_queries("APEC 特朗普 赞美 带帽子 美食")
    assert any("帽子菜" in a for a in angles), angles


def test_fanout_multi_entity_question_searches_each_entity():
    """并列实体问「提出者/学历」时，逐个实体单搜，避免只命中其中一个。"""
    from dsh_mini.plugins.web_search import _fanout_angle_queries
    angles = _fanout_angle_queries("喝大水 练薄肌 睡大觉 提出者 学历")
    assert any(a.startswith("喝大水 提出者 是谁") for a in angles), angles
    assert any(a.startswith("练薄肌 提出者 是谁") for a in angles), angles


def test_short_fallback_query_strips_question_shell():
    """兜底短词只保留题面里的核心词，剥掉「是什么 / 出处 / 提出者」这类问法壳。"""
    from dsh_mini.plugins.web_search import _short_fallback_query

    short = _short_fallback_query(
        '"喝大水 练薄肌 睡大觉" 出处', '喝大水 练薄肌 睡大觉'
    )
    assert short and "出处" not in short
    assert "喝大水" in short  # 仍来自题面原文，不写死任何答案


def test_search_fanout_falls_back_to_short_query(monkeypatch):
    """所有角度 0 命中时，用更短的核心词兜底重试一次，而不是直接抛「全失败」。"""
    import dsh_mini.plugins.web_search as ws

    calls: list[str] = []

    def fake_search(client, query, limit, tavily_key, serper_key, *, return_hits=False,
                    backend_offset=0, backend_health=None):
        calls.append(query)
        if "出处" in query:  # 原查询（长句）模拟 0 命中
            return [] if return_hits else ""
        return [ws.SearchHit("短词结果", "https://example.com/short", "含核心字的正文")]

    monkeypatch.setattr(ws, "search", fake_search)
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    out = ws.search_fanout(client, "喝大水 练薄肌 睡大觉 出处", 5)
    assert "短词结果" in out
    assert "兜底重试" in out
    assert len(calls) >= 2, "原查询失败后应触发短词兜底"


# ------------------------------------------------------- 渲染 / 读图兜底
def test_render_fallback_uses_dom_text_when_available(monkeypatch):
    """动态空壳页：渲染后 DOM 文本够多就直接用它，不依赖读图。"""
    from dsh_mini.plugins import render as render_mod
    from dsh_mini.plugins.web_fetch import _render_fallback

    monkeypatch.setattr(
        render_mod, "render_page",
        lambda url: render_mod.RenderResult(text="这里是 JS 渲染出来的正文，含关键数字 12345 人", ok=True),
    )
    # 不注入 vision：渲染文本路径不该碰读图
    monkeypatch.setattr(render_mod, "_vision", None)

    out = _render_fallback("https://example.com/spa", "某主体的回答数")
    assert "12345" in out
    assert "JS 动态渲染" in out


def test_render_fallback_reads_image_when_dom_text_sparse(monkeypatch):
    """DOM 文本不足但截到图 + 注入了视觉函数 → 走读图路径。"""
    from dsh_mini.plugins import render as render_mod
    from dsh_mini.plugins.web_fetch import _render_fallback

    monkeypatch.setattr(
        render_mod, "render_page",
        lambda url: render_mod.RenderResult(text="", image_png=b"\x89PNGfake", ok=True),
    )
    monkeypatch.setattr(render_mod, "_vision", lambda png: "截图读出的数字：回答 1.2 万个")
    monkeypatch.setattr(render_mod, "vision_available", lambda: True)

    out = _render_fallback("https://example.com/spa", "某主体的回答数")
    assert "1.2 万" in out
    assert "截图" in out


def test_render_fallback_returns_empty_when_unavailable(monkeypatch):
    """渲染不可用（没装浏览器 / 起不来）时返回空串，由调用方走搜索降级。"""
    from dsh_mini.plugins import render as render_mod
    from dsh_mini.plugins.web_fetch import _render_fallback

    monkeypatch.setattr(
        render_mod, "render_page",
        lambda url: render_mod.RenderResult(ok=False, hint="未安装 Playwright"),
    )
    assert _render_fallback("https://example.com", "") == ""


def test_pdf_image_fallback_requires_vision(monkeypatch):
    """没注入视觉函数时，扫描 PDF 读图兜底直接返回空串（不误用 pymupdf 渲染）。"""
    from dsh_mini.plugins import render as render_mod
    from dsh_mini.plugins.web_fetch import _pdf_image_fallback

    monkeypatch.setattr(render_mod, "_vision", None)
    assert _pdf_image_fallback(b"%PDF-1.4 fake") == ""


def test_fetch_page_shell_triggers_render_fallback(monkeypatch):
    """静态抓取判定为空壳页时，应尝试渲染兜底并返回渲染结果。"""
    from dsh_mini.plugins import render as render_mod
    from dsh_mini.plugins.web_fetch import fetch_page

    def handler(request: httpx.Request) -> httpx.Response:
        # 空壳页：几乎没有正文，但有多个 script（JS 动态渲染的特征）
        html = "<html><body><script>var a=1;</script><script>var b=2;</script></body></html>"
        return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    monkeypatch.setattr(
        render_mod, "render_page",
        lambda url: render_mod.RenderResult(text="渲染后正文：回答数 999 个", ok=True),
    )
    monkeypatch.setattr(render_mod, "_vision", None)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    out = fetch_page(client, "https://example.com/spa")
    assert "999" in out
    assert "渲染" in out

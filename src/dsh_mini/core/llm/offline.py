"""离线演示模型：用关键词规则模拟一次工具决策（无需 API Key、无需网络）。

目的是让「LLM → tool_call → 执行 → 回灌 → 回答」的链路在无网络环境下依然
可演示（中期检查现场很实用），同时也给 TUI 截图脚本提供确定性输出。

这一版的规则比上一版宽得多，原因是实测发现"答不出来"大多不是模型笨，而是
**根本没去查**：上一版只有「搜索 / 最新 / 新闻」这几个词会触发 web_search，
于是「牛来是啥原因急得喊妈妈？」「咕咕嘎嘎是哪个角色？」「赵丽颖和红果的纠纷
目前进展」这类问题直接被判成"不需要工具"，回答自然是一句废话。现在的路由：

1. 先看 URL → ``web_fetch``；
2. 再看"要不要图" → ``web_images``（含网络形象 / 风格 / 造型这类视觉词）；
3. 再看"是不是在问事"：疑问句、事实核查、梗、链接请求 → ``web_search``；
4. 问的是本项目能力（serper / 日志）→ 直接给能力说明，不去网上瞎搜；
5. 都不命中 → 本地工具 / 说明性回答。

查询词不直接丢整句：先去掉「帮我」「是什么」「对吗」这些壳子，再按
``core/knowledge/memes.py`` 的梗表补上「梗 / 出处 / 二创」这类上下文词。
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any, Mapping, Sequence

from ..knowledge import Meme, find_meme, meme_context
from ..text import clean_query, looks_like_sentence, score_overlap
from .chat import LLMResponse, ToolCall

__all__ = ["OfflineModel"]


class OfflineModel:
    """规则版模型：命中关键词就发一次 tool_call，否则给一段说明性回答。"""

    name = "offline-mock"

    _SEARCH_HINTS = (
        "搜索", "查一下", "查询", "最新", "新闻", "search", "look up", "find",
        # 链接 / 资料类
        "链接", "地址", "资料", "出处", "来源", "原视频", "官网",
        # 事实 / 时效类（"答不出来"的重灾区）
        "进展", "原因", "为什么", "为何", "多少", "数量", "准确率", "准确度", "成绩",
        "是谁", "哪个", "什么梗", "梗", "角色", "评价", "怎么样", "介绍", "区别",
        "对吗", "真的吗", "属实吗", "是不是真的", "消息",
    )
    #: 「要图」类说法：命中就调 web_images，而不是把整句丢给 web_search
    _IMAGE_HINTS = (
        "图片", "照片", "图像", "gif", "动图", "表情包", "梗图", "壁纸", "截图",
        "效果图", "配图", "头像", "海报", "长什么样", "网络形象", "造型", "穿搭",
    )
    #: 视觉类梗：梗表里有 image 词、句子里又带这些词 → 当成"要图"
    _VISUAL_INTENT = ("风格", "造型", "穿搭", "大片", "海报", "头像", "长什么样", "形象")
    #: 需要核对数字真伪的问题：检索词里补「官方」，让权威口径排在前面
    _FACT_CHECK = re.compile(r"对吗|真的吗|属实吗|准确吗|是不是真的|这个消息|这个说法")
    _URL_RE = re.compile(r"https?://[^\s，,。)）\"']+")
    #: 「照抄检索词」的聚合页：标题重合率很高但没信息量，选中它等于没回答
    _NOISY_TITLE = ("短视频大全", "在线观看", "免费观看", "高清在线", "观看入口", "下载")
    _NOISY_HOST = ("tv.360kan.com", "ai.so.com", "so.com/s?", "hao.360")
    _CALC_RE = re.compile(r"[-+*/()\d.\s]{3,}")
    # 「帮我搜索一下 X 是什么」→ 真正该送去搜索的关键词是 X
    _SEARCH_PREFIX = re.compile(
        r"^(?:请|帮我|帮忙|麻烦|我想|我要|能不能|可以)?\s*(?:联网|上网)?\s*"
        r"(?:搜索一下|搜索|搜一下|搜搜|搜|查一下|查询|查找|查|找一下|找|look up|search)\s*(?:一下)?\s*",
        re.IGNORECASE,
    )
    #: 本项目能力说明：不联网、直接答，避免"问功能却去搜网页"
    _CAPABILITIES: tuple[tuple[re.Pattern[str], str], ...] = (
        (
            re.compile(r"serper", re.IGNORECASE),
            "Serper 已经接好了：在 .env 里设置 SERPER_API_KEY（或给 web_search 配 "
            "serper_api_key）之后，web_search 会优先请求 https://google.serper.dev/search "
            "的 JSON 结果；请求失败或没配 key 时自动降级到 360 → Bing → DuckDuckGo。\n"
            "也就是说 serper 是可选的\"加速器\"，不是硬依赖：不配 key 也能搜。",
        ),
        (
            re.compile(r"\b(?:log|logs|trace|日志)\b", re.IGNORECASE),
            "message 与 trace 已经落盘：聊天时默认写\n"
            "  logs/messages-YYYYMMDD.jsonl   # 用户问题 / 工具结果 / 最终回答\n"
            "  logs/trace-YYYYMMDD.jsonl      # 请求、tool_call、tool_result、final 全量事件\n"
            "用 `dsh-mini chat --log-dir logs` 指定目录、`--no-log` 关闭；"
            "`dsh-mini log -n 20` 可以直接看最近 20 条 trace。",
        ),
    )

    def __init__(self) -> None:
        self._seq = 0

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> LLMResponse:
        available = {item["function"]["name"] for item in (tools or [])}
        last = messages[-1] if messages else {"role": "user", "content": ""}

        # 已经有工具结果 → 给一个收尾回答，避免死循环
        if last.get("role") == "tool":
            if "web_search" in available:
                retry = self._retry_query(messages)
                if retry:
                    return self._tool_call(
                        "web_search",
                        {"query": retry},
                        "这批结果跟问题对不上，我换个关键词再搜一次。",
                    )
            return LLMResponse(content=self._summarize(messages))

        text = str(last.get("content") or "").strip()
        low = text.lower()
        meme = find_meme(text)

        url = self._URL_RE.search(text)
        if url and "web_fetch" in available:
            return self._tool_call("web_fetch", {"url": url.group(0)}, "我先抓取这个网页。")

        # 「要图」优先于「搜索」：``搜索一下科比梗图`` 该走图片检索，不是网页检索
        wants_image = any(hint in low for hint in self._IMAGE_HINTS) or bool(
            meme and meme.image and any(hint in text for hint in self._VISUAL_INTENT)
        )
        if "web_images" in available and wants_image:
            return self._tool_call("web_images", {"query": self._image_query(text, meme)}, "我先找几张图。")

        # 网页检索：显式搜索词 / 疑问句 / 事实核查 / 命中梗表 / 要链接
        if "web_search" in available and (
            any(hint in low for hint in self._SEARCH_HINTS)
            or looks_like_sentence(text)
            or meme is not None
        ):
            return self._tool_call(
                "web_search", {"query": self._search_query(text, meme)}, "我先联网查一下。"
            )

        for pattern, answer in self._CAPABILITIES:
            if pattern.search(text):
                return LLMResponse(content=answer)
        if "now" in available and any(hint in text for hint in ("几点", "时间")):
            return self._tool_call("now", {}, "我看一下当前时间。")
        if "echo" in available and any(hint in text.lower() for hint in ("回显", "echo")):
            return self._tool_call("echo", {"text": text[:60]}, "我把这段文字回显一下。")
        if "calculator" in available:
            expression = self._extract_expression(text)
            if expression:
                return self._tool_call("calculator", {"expression": expression}, "我算一下。")

        return LLMResponse(
            content=(
                "（离线演示模式，未调用真实模型）\n\n"
                f"已收到你的问题：{text}\n\n"
                "当前使用的是规则模拟模型，只能演示工具调用链路，不能生成语义回答。\n"
                "在 .env 中配置 DEEPSEEK_API_KEY 后重新启动，即可获得真实回答。"
            )
        )

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _augment(base: str, extra: str) -> str:
        """把梗表里的检索词补进查询，已经在句子里出现的词不再重复追加。"""
        words: list[str] = []
        for word in extra.split():
            if word.lower() not in base.lower() and word not in words:
                words.append(word)
        return f"{base} {' '.join(words)}".strip() if words else base

    def _image_query(self, text: str, meme: Meme | None) -> str:
        """图片检索词：去壳子 + 梗表的 image 词（``梁文锋`` → 加「肌肉猛男 二创」）。"""
        base = self._SEARCH_PREFIX.sub("", text).strip()
        base = clean_query(base) or base
        if meme:
            base = self._augment(base, meme.image or meme.search)
        return base[:120]

    def _search_query(self, text: str, meme: Meme | None) -> str:
        """网页检索词：去壳子 + 事实核查补「官方」+ 梗表补充词。"""
        query = self._SEARCH_PREFIX.sub("", text).strip()
        query = clean_query(query) or query
        if self._FACT_CHECK.search(text) and "官方" not in query:
            query = f"{query} 官方"
        if meme:
            query = self._augment(query, meme.search)
        return query[:120]

    def _extract_expression(self, text: str) -> str:
        """从中文句子里捞出数学表达式，例如「帮我算一下 (12+8)*3/5 等于多少」。"""
        if self._CALC_RE.fullmatch(text):
            return text
        # 候选片段按长度降序试解析，能通过 ast 解析的才算表达式（避免括号不配对）
        candidates = sorted(re.findall(r"[0-9.()+\-*/% ]{3,}", text), key=len, reverse=True)
        for candidate in candidates:
            expression = candidate.strip()
            if not re.search(r"\d", expression):
                continue
            try:
                ast.parse(expression, mode="eval")
            except SyntaxError:
                continue
            return expression
        return ""

    def _tool_call(self, name: str, arguments: Mapping[str, Any], content: str) -> LLMResponse:
        self._seq += 1
        call = ToolCall(
            id=f"offline-{name}-{self._seq}",
            name=name,
            arguments=json.dumps(dict(arguments), ensure_ascii=False),
        )
        return LLMResponse(content=content, tool_calls=[call])

    def _retry_query(self, messages: Sequence[Mapping[str, Any]]) -> str:
        """结果不相关时，用梗表里更稳的检索词再搜一次（最多一次，防死循环）。

        「注意: 重合度只有 0%」是 ``web_search`` 给出的「这批结果没对上」信号；
        此时直接拿它作答等于复述无关内容，所以换成 ``Meme.search`` 再试一次。
        """
        user_text = ""
        tool_count = 0
        low_quality = False
        for message in reversed(messages):
            role = message.get("role")
            if role == "user":
                user_text = str(message.get("content") or "")
                break
            if role == "tool":
                tool_count += 1
                if "注意:" in str(message.get("content") or ""):
                    low_quality = True
        if not low_quality or tool_count > 1:
            return ""  # 只重试一次
        meme = find_meme(user_text)
        if meme is not None and meme.search:
            return meme.search[:120]
        return ""

    def _pick_hit(self, user_text: str, body: str) -> tuple[str, str] | None:
        """从工具结果里挑一条最贴近问题的结果（按标题+摘要的词元重合率）。

        搜索引擎的第一条不一定是答案：「牛来」这种梗名会先召回同名电影条目；
        回调里还会混进「XX 短视频大全」「在线观看」这类聚合页 —— 它们的标题
        照抄了检索词，重合率反而最高，所以整类排除（只剩这类时才兜底用）。
        """
        matches = list(re.finditer(r"^\s*(\d+)\.\s*(.+)$", body, flags=re.M))
        if not matches:
            return None
        ranked: list[tuple[float, str, str]] = []
        noisy: list[tuple[float, str, str]] = []
        for match in matches:
            title = match.group(2).strip()
            tail = body[match.end() : match.end() + 500]
            snippet = ""
            for line in tail.splitlines():
                line = line.strip()
                if not line or line.startswith("http") or line.startswith("注意"):
                    continue
                snippet = line
                break
            item = (score_overlap(user_text, f"{title} {snippet}"), title, snippet)
            if any(word in title for word in self._NOISY_TITLE) or any(
                host in tail for host in self._NOISY_HOST
            ):
                noisy.append(item)  # 全是聚合页时才退而求其次
            else:
                ranked.append(item)
        pool = ranked or noisy
        if not pool:
            return None
        pool.sort(key=lambda item: item[0], reverse=True)
        _, title, snippet = pool[0]
        return title, snippet

    def _summarize(self, messages: Sequence[Mapping[str, Any]]) -> str:
        user_text = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                user_text = str(message.get("content") or "")
                break

        collected: list[str] = []
        for message in reversed(messages):
            if message.get("role") == "user":
                break
            if message.get("role") == "tool":
                collected.append(str(message.get("content") or ""))
        collected.reverse()
        body = "\n\n".join(collected) or "（工具没有返回内容）"
        if len(body) > 2000:
            body = body[:2000] + "\n…（已截断）"

        blocks = ["（离线演示模式，未调用真实模型）"]
        context = meme_context(user_text)
        if context:
            blocks.extend(["先按内置梗表确认它是什么：", context, ""])

        # 先给一句结论再摆原文：这样离线演示看起来是在回答，而不是把结果原样倒出来
        pick = self._pick_hit(user_text, body)
        if pick is not None:
            title, snippet = pick
            blocks.append(f"检索结果里最贴近问题的是：《{title}》")
            if snippet:
                blocks.append(f"它的摘要是：{snippet}")
            blocks.append("")

        blocks.extend(
            [
                "工具返回结果如下：",
                "",
                body,
                "",
                "配置 DEEPSEEK_API_KEY 后，模型会基于这些结果生成正式回答。",
            ]
        )
        return "\n".join(blocks)

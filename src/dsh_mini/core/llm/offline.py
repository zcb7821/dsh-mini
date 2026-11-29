"""离线演示模型：用关键词规则模拟一次工具决策（无需 API Key、无需网络）。

目的是让「LLM → tool_call → 执行 → 回灌 → 回答」的链路在无网络环境下依然
可演示（中期检查现场很实用），同时也给 TUI 截图脚本提供确定性输出。
"""

from __future__ import annotations

import ast
import json
import re
from typing import Any, Mapping, Sequence

from .chat import LLMResponse, ToolCall

__all__ = ["OfflineModel"]


class OfflineModel:
    """规则版模型：命中关键词就发一次 tool_call，否则给一段说明性回答。"""

    name = "offline-mock"

    _SEARCH_HINTS = ("搜索", "查一下", "查询", "最新", "新闻", "search", "look up", "find")
    _URL_RE = re.compile(r"https?://[^\s，,。)）\"']+")
    _CALC_RE = re.compile(r"[-+*/()\d.\s]{3,}")
    # 「帮我搜索一下 X 是什么」→ 真正该送去搜索的关键词是 X
    _SEARCH_PREFIX = re.compile(
        r"^(?:请|帮我|帮忙|麻烦|我想|我要|能不能|可以)?\s*(?:联网|上网)?\s*"
        r"(?:搜索一下|搜索|搜一下|搜搜|搜|查一下|查询|查找|查|找一下|找|look up|search)\s*(?:一下)?\s*",
        re.IGNORECASE,
    )
    _QUERY_TAIL = re.compile(
        r"(?:是什么意思|是什么|什么意思|怎么样|怎么用|咋样|为什么|多少|吗|吧|呢|啊|嘛|？|\?|。|！|!|，|,)+$"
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
            return LLMResponse(content=self._summarize(messages))

        text = str(last.get("content") or "").strip()
        url = self._URL_RE.search(text)
        if url and "web_fetch" in available:
            return self._tool_call("web_fetch", {"url": url.group(0)}, "我先抓取这个网页。")
        if any(hint in text.lower() for hint in self._SEARCH_HINTS) and "web_search" in available:
            return self._tool_call("web_search", {"query": self._extract_query(text)}, "我先联网搜索一下。")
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

    def _extract_query(self, text: str) -> str:
        """把口语化的句子收敛成搜索关键词（去掉「帮我搜索一下」「是什么」这类壳）。"""
        query = self._SEARCH_PREFIX.sub("", text).strip()
        query = self._QUERY_TAIL.sub("", query).strip(" \t，,。.！!？?")
        return query or text[:80]

    def _tool_call(self, name: str, arguments: Mapping[str, Any], content: str) -> LLMResponse:
        self._seq += 1
        call = ToolCall(
            id=f"offline-{name}-{self._seq}",
            name=name,
            arguments=json.dumps(dict(arguments), ensure_ascii=False),
        )
        return LLMResponse(content=content, tool_calls=[call])

    def _summarize(self, messages: Sequence[Mapping[str, Any]]) -> str:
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
        return (
            "（离线演示模式，未调用真实模型）工具返回结果如下：\n\n"
            f"{body}\n\n"
            "配置 DEEPSEEK_API_KEY 后，模型会基于这些结果生成正式回答。"
        )

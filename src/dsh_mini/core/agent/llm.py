"""LLM 适配层：DeepSeek（OpenAI 兼容接口）+ 离线演示模型。

抽象出 :class:`ChatModel` 协议，agent 只依赖 ``chat(messages, tools) -> LLMResponse``，
于是：

* 接真实模型时用 :class:`DeepSeekModel`；
* 没 API Key / 没额度时用 :class:`OfflineModel`，仍能完整演示 tool_calls 链路；
* 单元测试里注入脚本化的假模型，不产生任何网络请求。
"""

from __future__ import annotations

import ast
import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence

import httpx

__all__ = [
    "ChatModel",
    "DeepSeekModel",
    "LLMError",
    "LLMResponse",
    "OfflineModel",
    "ToolCall",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
]

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class LLMError(RuntimeError):
    """模型调用失败（鉴权、网络、限流、返回格式异常等）。"""


@dataclass
class ToolCall:
    """模型发起的一次工具调用；``arguments`` 保持 API 原样的 JSON 字符串。"""

    id: str
    name: str
    arguments: str = "{}"

    @classmethod
    def from_api(cls, data: Mapping[str, Any]) -> "ToolCall":
        function = data.get("function") or {}
        return cls(
            id=str(data.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
            name=str(function.get("name") or ""),
            arguments=str(function.get("arguments") or "{}"),
        )

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class LLMResponse:
    """一次模型返回：要么是最终回答，要么是一批工具调用（也可能两者都有）。"""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)


class ChatModel(Protocol):
    """agent 需要的最小模型接口。"""

    name: str

    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> LLMResponse:  # pragma: no cover - 协议声明
        ...


class DeepSeekModel:
    """DeepSeek Chat Completions（OpenAI 兼容）客户端，带重试与错误归一化。"""

    name: str

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        temperature: float = 0.3,
        timeout: float = 60.0,
        max_retries: int = 2,
    ) -> None:
        self.api_key = (api_key or os.getenv("DEEPSEEK_API_KEY") or "").strip()
        if not self.api_key:
            raise LLMError("缺少 DEEPSEEK_API_KEY：请在 .env 中配置，或加 --offline 使用离线演示模型")
        self.base_url = (base_url or os.getenv("DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.name = model or os.getenv("DSH_MIN_MODEL") or DEFAULT_MODEL
        self.temperature = temperature
        self.max_retries = max(0, max_retries)
        self._client = httpx.Client(
            timeout=timeout,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )

    # ------------------------------------------------------------------ 请求
    def chat(
        self,
        messages: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.name,
            "messages": list(messages),
            "temperature": self.temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self._client.post(f"{self.base_url}/chat/completions", json=payload)
                if response.status_code >= 400:
                    raise LLMError(_api_error(response))
                return _parse_response(response.json())
            except (httpx.HTTPError, LLMError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))  # 简单退避，应付偶发 429/超时
        raise LLMError(f"调用 DeepSeek 失败（已重试 {self.max_retries} 次）：{last_error}")

    # ---------------------------------------------------------------- 资源释放
    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "DeepSeekModel":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def _api_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}: {response.text[:300]}"
    error = payload.get("error") if isinstance(payload, Mapping) else None
    message = error.get("message") if isinstance(error, Mapping) else None
    return f"HTTP {response.status_code}: {message or json.dumps(payload, ensure_ascii=False)[:300]}"


def _parse_response(payload: Mapping[str, Any]) -> LLMResponse:
    choices = payload.get("choices") or []
    if not choices:
        raise LLMError(f"返回中没有 choices：{json.dumps(payload, ensure_ascii=False)[:300]}")
    message = choices[0].get("message") or {}
    return LLMResponse(
        content=message.get("content") or "",
        tool_calls=[ToolCall.from_api(item) for item in (message.get("tool_calls") or [])],
        usage=dict(payload.get("usage") or {}),
    )


class OfflineModel:
    """离线演示模型：用关键词规则模拟一次工具决策。

    没有任何网络请求，目的是让「LLM → tool_call → 执行 → 回灌 → 回答」的链路在
    无 API Key、无网络的环境下依然可演示（中期检查现场很实用）。
    """

    name = "offline-mock"

    _SEARCH_HINTS = ("搜索", "查一下", "查询", "最新", "新闻", "search", "look up", "find")
    _URL_RE = re.compile(r"https?://[^\s，,。)）\"']+")
    _CALC_RE = re.compile(r"[-+*/()\d.\s]{3,}")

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
            return self._tool_call("web_search", {"query": text[:80]}, "我先联网搜索一下。")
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

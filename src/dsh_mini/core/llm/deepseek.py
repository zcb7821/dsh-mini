"""DeepSeek 适配：OpenAI 兼容的 ``/chat/completions``，带重试与错误归一化。

只依赖 :mod:`chat` 里的协议与数据结构，换模型时 agent / 循环都不用改。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Mapping, Sequence

import httpx

from .chat import DEFAULT_BASE_URL, DEFAULT_MODEL, LLMError, LLMResponse, ToolCall

__all__ = ["DeepSeekModel"]


class DeepSeekModel:
    """DeepSeek Chat Completions 客户端。"""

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
        # 某些代理环境的 CA 链不完整（自建根 CA 没进 bundle），TLS 会报
        # CERTIFICATE_VERIFY_FAILED。评测平台注入的是完整 CA，默认严格校验不动；
        # 只在显式设 DSH_TLS_INSECURE=1 时放宽，供本地自测 / 特殊代理排障。
        insecure = os.getenv("DSH_TLS_INSECURE", "").strip() in ("1", "true", "yes")
        self._client = httpx.Client(
            timeout=timeout,
            verify=False if insecure else True,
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
        temperature: float | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.name,
            "messages": list(messages),
            # 单次覆盖：工具决策用默认温度（探索），最终作答传低温（确定）。
            "temperature": self.temperature if temperature is None else temperature,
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

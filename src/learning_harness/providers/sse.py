# -*- coding: utf-8 -*-
"""SSE 流式输出(MOD-008): 断流/超时有明确终态, 不伪装成完整响应。"""
from __future__ import annotations

import json

import httpx

from ..core import errors
from ..core.config import ProviderConfig, api_key_header_safe


class SSEStream:
    """用法:
        stream = SSEStream(provider, messages)
        async for delta in stream: ...
        if not stream.complete: ...  # 断流: 已收到的内容不完整
    """

    def __init__(self, provider: ProviderConfig, messages: list[dict],
                 overrides: dict | None = None, client: httpx.AsyncClient | None = None):
        if not provider.capabilities.supports_streaming:
            raise errors.MODEL_BAD_RESPONSE("该 Provider 不支持流式输出(capabilities.supports_streaming=false)")
        self.p = provider
        self.messages = messages
        self.overrides = overrides or {}
        self._client = client
        self._resp = None
        self._lines = None
        self.parts: list[str] = []
        self.complete: bool = False
        self.error: str = ""
        self.usage: dict = {}

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._resp is None:
            await self._open()
            # 行迭代器只能建一次: 每次重建都会从响应开头重读, 导致首个片段被无限重复
            self._lines = self._resp.aiter_lines()
        while True:
            try:
                line = await self._lines.__anext__()
            except StopAsyncIteration:
                # 流结束但没看到 [DONE] —— 明确标记为断流
                self.error = "stream ended without [DONE]"
                await self._close()
                raise
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                self.complete = True
                await self._close()
                raise StopAsyncIteration
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            usage = chunk.get("usage")
            if usage:
                self.usage = usage
            choices = chunk.get("choices") or []
            delta = (choices[0].get("delta") or {}).get("content") if choices else None
            if delta:
                self.parts.append(delta)
                return delta

    async def _open(self) -> None:
        from .openai_compatible_chat import ChatProvider

        caps = self.p.capabilities
        body: dict = {"model": self.p.model_name, "messages": self.messages, "stream": True}
        candidates = {"temperature": self.p.temperature, "max_tokens": self.p.max_tokens}
        candidates.update(self.overrides)
        for k, v in candidates.items():
            if k in self.p.param_whitelist and k not in caps.incompatible_params \
                    and (caps.supported_params is None or k in caps.supported_params):
                body[k] = v
        thinking = self.p.thinking_param()  # 与非流式一致: 显式选择才发送
        if thinking is not None and "thinking" not in caps.incompatible_params \
                and (caps.supported_params is None or "thinking" in caps.supported_params):
            body["thinking"] = thinking
        headers = {"Content-Type": "application/json", "User-Agent": "learning-harness/0.1"}
        if self.p.resolved_api_key:
            if not api_key_header_safe(self.p.resolved_api_key):
                raise errors.MODEL_AUTH_ERROR(
                    "API Key 含有非 ASCII 字符, 无法放进 Authorization 头; "
                    "请重新运行 learning-harness setup 只粘贴 Key 本体")
            headers["Authorization"] = f"Bearer {self.p.resolved_api_key}"
        client = self._client or httpx.AsyncClient(timeout=self.p.timeout_s)
        try:
            self._resp = await client.send(
                client.build_request("POST", self.p.endpoint, headers=headers, json=body),
                stream=True)
        except httpx.TimeoutException as e:
            raise errors.MODEL_TIMEOUT(f"流式请求超时: {type(e).__name__}") from e
        except httpx.HTTPError as e:
            raise errors.MODEL_UNAVAILABLE(f"网络错误: {type(e).__name__}") from e
        if self._resp.status_code != 200:
            code = self._resp.status_code
            try:
                await self._resp.aread()
                server = ChatProvider(self.p)._safe_server_message(self._resp)
            except Exception:
                server = ""
            await self._resp.aclose()
            raise ChatProvider.classify_status(code, server)

    async def _close(self) -> None:
        if self._resp is not None:
            await self._resp.aclose()
            self._resp = None

    @property
    def content(self) -> str:
        return "".join(self.parts)

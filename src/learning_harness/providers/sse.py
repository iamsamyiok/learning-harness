# -*- coding: utf-8 -*-
"""SSE 流式输出(MOD-008): 断流/超时有明确终态, 不伪装成完整响应。"""
from __future__ import annotations

import asyncio
import json
import time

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
        self._chars = 0
        self.complete: bool = False
        self.error: str = ""
        self.usage: dict = {}
        self._owned_client = None
        self._deadline: float | None = None

    def __aiter__(self):
        return self

    async def __anext__(self) -> str:
        if self._resp is None:
            # 总预算(含全部片段): 渠道每隔一会儿滴一个片段时, 单次读超时
            # 永远不触发, 此前可无限拖住整轮(2026-12-30 流式探针实证)
            budget = float(self.overrides.get("timeout_s") or self.p.timeout_s or 90)
            self._deadline = time.monotonic() + max(5.0, budget)
            await self._open()
            # 行迭代器只能建一次: 每次重建都会从响应开头重读, 导致首个片段被无限重复
            self._lines = self._resp.aiter_lines()
        while True:
            remaining = (self._deadline or 0) - time.monotonic()
            if remaining <= 0:
                self.error = "stream total budget exceeded"
                await self._close()
                raise errors.MODEL_TIMEOUT("等模型流式回复等太久了, 已停止。稍等再试, 或换个模型。")
            try:
                line = await asyncio.wait_for(self._lines.__anext__(), remaining)
            except (asyncio.TimeoutError, TimeoutError):
                self.error = "stream total budget exceeded"
                await self._close()
                raise errors.MODEL_TIMEOUT("等模型流式回复等太久了, 已停止。稍等再试, 或换个模型。")
            except StopAsyncIteration:
                # 流结束但没看到 [DONE] —— 明确标记为断流
                self.error = "stream ended without [DONE]"
                await self._close()
                raise
            except httpx.HTTPError as e:
                self.error = f"stream transport error: {type(e).__name__}"
                await self._close()
                raise errors.MODEL_UNAVAILABLE("模型流式回复中途断了。稍等再试, 或换个模型。") from e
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
            if not isinstance(chunk, dict):
                continue  # 畸形片段(列表/字符串)此前 AttributeError 崩整轮
            if chunk.get("error"):
                # 流中途错误事件此前被吞, 还可能以 [DONE] 伪装完整空回答
                self.error = "stream error event"
                await self._close()
                raise errors.MODEL_UNAVAILABLE("模型渠道在回复中途报错了。稍等再试, 或换个模型。")
            usage = chunk.get("usage")
            if isinstance(usage, dict) and usage:
                self.usage = usage
            choices = chunk.get("choices")
            if not isinstance(choices, list) or not choices:
                continue
            first = choices[0]
            if not isinstance(first, dict):
                continue
            delta_obj = first.get("delta")
            if not isinstance(delta_obj, dict):
                continue
            raw = delta_obj.get("content")
            if isinstance(raw, list):  # 分段 content 与非流式归一化一致
                delta = "".join(
                    str(x.get("text") or x.get("content") or "") if isinstance(x, dict)
                    else x if isinstance(x, str) else "" for x in raw)
            elif isinstance(raw, str):
                delta = raw
            else:
                continue
            if delta:
                self._chars += len(delta)
                if self._chars > 2_000_000:  # 与其它载入面一致的 2MB 级上限
                    self.error = "stream content too large"
                    await self._close()
                    raise errors.MODEL_BAD_RESPONSE("模型流式回复太长了, 已停止。可以把任务拆小一点再试。")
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
        client = self._client
        if client is None:
            client = self._owned_client = ChatProvider._make_client(self.p)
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
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    async def aclose(self) -> None:
        await self._close()

    @property
    def content(self) -> str:
        return "".join(self.parts)

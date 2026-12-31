# -*- coding: utf-8 -*-
"""流式探针回归(2026-12-30): 畸形片段/错误事件/超长/断流不伪装完整。"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from learning_harness.core import errors
from learning_harness.core.config import ProviderConfig
from learning_harness.providers.openai_compatible_chat import FailoverChatProvider
from learning_harness.providers.sse import SSEStream


def _prov(pid="t"):
    return ProviderConfig(id=pid, base_url="https://example.invalid/v1",
                          model_name="m", api_key="sk-test")


def _run(body: bytes):
    async def go():
        transport = httpx.MockTransport(lambda r: httpx.Response(200, content=body))
        stream = SSEStream(_prov(), [{"role": "user", "content": "hi"}],
                           client=httpx.AsyncClient(transport=transport))
        deltas = [d async for d in stream]
        return deltas, stream
    return asyncio.run(go())


def test_malformed_chunks_do_not_crash():
    body = (b'data: [1,2]\n\ndata: "x"\n\ndata: {"choices":["x"]}\n\n'
            b'data: {"choices":[{"delta":{"content":[{"type":"text","text":"hi"}]}}]}\n\n'
            b'data: [DONE]\n\n')
    deltas, stream = _run(body)
    assert deltas == ["hi"] and stream.complete and stream.content == "hi"


def test_error_event_not_swallowed_as_complete_empty():
    with pytest.raises(errors.MODEL_UNAVAILABLE):
        _run(b'data: {"error":{"message":"boom"}}\n\ndata: [DONE]\n\n')


def test_oversized_stream_rejected():
    body = b'data: {"choices":[{"delta":{"content":"' + b"x" * 2_100_000 + b'"}}]}\n\ndata: [DONE]\n\n'
    with pytest.raises(errors.MODEL_BAD_RESPONSE):
        _run(body)


def test_failover_stream_switches_before_first_delta_only():
    class P:
        def __init__(self, fail_after_delta=False, ok=False):
            self.fail_after_delta, self.ok = fail_after_delta, ok

        async def chat_stream(self, messages, overrides=None):
            if self.ok:
                yield {"delta": "ok"}
                yield {"content": "ok", "complete": True}
                return
            if self.fail_after_delta:
                yield {"delta": "half"}
            raise errors.MODEL_UNAVAILABLE("down")

    cfgs = [_prov("a"), _prov("b")]
    made = [P(), P(ok=True)]
    fo = FailoverChatProvider(cfgs, provider_factory=lambda pc: made.pop(0))
    chunks = asyncio.run(_collect(fo))
    assert chunks[-1]["content"] == "ok" and fo.last_used == "b"

    made = [P(fail_after_delta=True), P(ok=True)]
    fo = FailoverChatProvider(cfgs, provider_factory=lambda pc: made.pop(0))
    chunks = asyncio.run(_collect(fo))
    # 断流半截不再丢弃报错: partial 汇总交回上层断点续答(2026-12-30)
    assert chunks[-1]["complete"] is False and chunks[-1]["partial"] is True
    assert chunks[-1]["content"] == "half"


async def _collect(fo):
    return [c async for c in fo.chat_stream([{"role": "user", "content": "hi"}])]

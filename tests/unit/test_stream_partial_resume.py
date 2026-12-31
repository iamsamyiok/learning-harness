# -*- coding: utf-8 -*-
"""2026-12-30 响应中断机制: 半截保留/断点续答/失败部分成果兜底。

用户问题: 模型响应没出来或中断, 会不会整个程序没输出。
机制: provider 断流保留 partial → orchestrator 断点续答补全 →
续答也失败则 reply 带已完成步骤/产物/半截内容, 绝不零输出。
"""
import asyncio
import json
import os

import httpx
import pytest

from learning_harness.core import errors
from learning_harness.core.config import ProviderConfig
from learning_harness.providers.openai_compatible_chat import ChatProvider
from tests.conftest import final, make_orch, tool_call


def _sse_provider(body: bytes):
    cfg = ProviderConfig(id="t", base_url="https://example.invalid/v1",
                         model_name="m", api_key="<redacted>")
    cfg.capabilities.supports_streaming = True
    transport = httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    return ChatProvider(cfg, client=httpx.AsyncClient(transport=transport))


@pytest.mark.asyncio
async def test_provider_stream_break_keeps_partial():
    # 出了半截后流结束(无 [DONE]): partial 汇总交回, 不抛错丢弃
    body = (b'data: {"choices":[{"delta":{"content":"half-"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"done"}}]}\n\n')
    chunks = [c async for c in _sse_provider(body).chat_stream(
        [{"role": "user", "content": "hi"}])]
    assert chunks[-1]["complete"] is False and chunks[-1]["partial"] is True
    assert chunks[-1]["content"] == "half-done"


@pytest.mark.asyncio
async def test_provider_stream_no_output_still_raises():
    # 一个字都没出来就断: 照常报错, 上层可换渠道
    with pytest.raises(errors.HarnessError):
        [c async for c in _sse_provider(b"").chat_stream(
            [{"role": "user", "content": "hi"}])]


class _BreakThenContinueProvider:
    """第一次流式断在 JSON 半截, 续答补全剩余部分。"""

    def __init__(self, fail_continuation=False):
        self.calls = 0
        self.fail_continuation = fail_continuation
        self.seen = []

    async def chat_stream(self, messages, overrides=None):
        self.calls += 1
        self.seen.append(messages)
        if self.calls == 1:
            yield {"delta": '{"type":"final","content":"答'}
            yield {"content": '{"type":"final","content":"答',
                   "complete": False, "partial": True,
                   "error_code": "MODEL_UNAVAILABLE", "usage": {},
                   "model": "m", "latency_ms": 1}
            return
        if self.fail_continuation:
            yield {"delta": "案"}
            yield {"content": "案", "complete": False, "partial": True,
                   "error_code": "MODEL_UNAVAILABLE", "usage": {},
                   "model": "m", "latency_ms": 1}
            return
        yield {"delta": '案完整"}'}
        yield {"content": '案完整"}', "complete": True, "usage": {},
               "model": "m", "latency_ms": 1}


def _stream_orch(cfg, provider):
    orch, log, ws = make_orch(cfg, [])
    orch.provider = provider
    cfg.stream_terminal = True
    return orch, log, ws


@pytest.mark.asyncio
async def test_orchestrator_resumes_from_breakpoint(cfg):
    provider = _BreakThenContinueProvider()
    orch, log, _ = _stream_orch(cfg, provider)
    result = await orch.run("回答问题")
    assert result["status"] == "done" and "答案完整" in result["reply"]
    assert provider.calls == 2
    # 续答请求带半截内容与继续指令
    cont = json.dumps(provider.seen[1], ensure_ascii=False)
    assert "中途中断" in cont and "答" in cont
    types = [t for t, _ in log]
    assert "model.stream_interrupted" in types
    assert "model.stream_resumed" in types


@pytest.mark.asyncio
async def test_continuation_failure_returns_partial_not_zero(cfg):
    provider = _BreakThenContinueProvider(fail_continuation=True)
    orch, _, _ = _stream_orch(cfg, provider)
    result = await orch.run("回答问题")
    assert result["status"] == "error" and result["partial"] is True
    assert "部分成果" in result["reply"]
    assert "答" in result["reply"]  # 已生成半截没丢


@pytest.mark.asyncio
async def test_model_failure_after_steps_returns_partial成果(cfg):
    # 非流式: 先成功写文件, 下一轮模型全渠道失败 → reply 带部分成果
    orch, _, ws = make_orch(cfg, [
        tool_call("workspace.write_file", path="out.txt", content="成果内容"),
        errors.MODEL_UNAVAILABLE("渠道全挂"),
    ])
    result = await orch.run("写文件")
    assert result["status"] == "error" and result["partial"] is True
    assert "部分成果" in result["reply"] and "out.txt" in result["reply"]
    assert os.path.exists(os.path.join(ws, "out.txt"))

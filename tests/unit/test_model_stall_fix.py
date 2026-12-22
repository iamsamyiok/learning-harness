# -*- coding: utf-8 -*-
"""模型调用卡死回归(2026-12-22 用户日志): 思考占满空回答等 89 秒,
旧 plan 加额度仍开思考再等满 120 秒, 外层重试叠加总拖 473 秒手动停;
后续回复格式不对连重说两次。"""
import asyncio
import json
import time

import httpx
import pytest

from learning_harness.core import errors
from learning_harness.core.config import PRESETS, HarnessConfig, ProviderConfig
from learning_harness.harness.action_parser import parse_action
from learning_harness.providers.openai_compatible_chat import ChatProvider


def _resp(content, finish="stop", reasoning=""):
    msg = {"role": "assistant", "content": content}
    if reasoning:
        msg["reasoning_content"] = reasoning
    return {"choices": [{"message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 100,
                      "total_tokens": 110}, "model": "think-model"}


def _provider(handler, **kw):
    cfg = ProviderConfig(id="t", base_url="https://api.example.com/v1",
                         model_name="think-model", api_key="sk-test",
                         max_tokens=100, **kw)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ChatProvider(cfg, client=client)


@pytest.mark.asyncio
async def test_empty_first_immediately_thinking_off_no_third_round():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(200, json=_resp(None, "length", "想" * 7000))
        return httpx.Response(200, json=_resp('{"type":"final","content":"好了"}'))

    prov = _provider(handler)
    out = await prov.chat([{"role": "user", "content": "hi"}])
    assert "好了" in out["content"]
    assert len(calls) == 2                       # 不再第三轮空转
    assert calls[1]["thinking"] == {"type": "disabled"}  # 首次空回答立即关思考
    assert calls[1]["max_tokens"] == 200
    # 本渠道出现过空回答: 下一次调用直接关思考, 不先等一轮
    await prov.chat([{"role": "user", "content": "hi2"}])
    assert calls[2]["thinking"] == {"type": "disabled"}


@pytest.mark.asyncio
async def test_empty_twice_fails_fast():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(200, json=_resp(None, "length", "想" * 8000))

    prov = _provider(handler)
    with pytest.raises(errors.HarnessError) as ei:
        await prov.chat([{"role": "user", "content": "hi"}])
    assert ei.value.code == "MODEL_EMPTY_RESPONSE"
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_total_budget_hard_cap_message_matches():
    """慢渠道: 单次调用总等待不超过 timeout_s, 提示秒数与实际一致。"""
    async def handler(request):
        await asyncio.sleep(30)
        return httpx.Response(200, json=_resp("late"))

    prov = _provider(handler, timeout_s=5)
    started = time.monotonic()
    with pytest.raises(errors.HarnessError) as ei:
        await prov.chat([{"role": "user", "content": "hi"}])
    elapsed = time.monotonic() - started
    assert ei.value.code == "MODEL_TIMEOUT"
    assert elapsed < 8                            # 硬上限生效, 不等 30 秒
    assert "5 秒" in ei.value.message_safe        # 提示与上限一致


def test_presets_default_thinking_off_and_budgets():
    for preset in PRESETS.values():
        assert preset["thinking"] == "disabled"
    cfg = HarnessConfig()
    assert cfg.model_turn_timeout_s <= 120
    assert cfg.run_timeout_s <= 900


def test_parser_tolerant_variants_no_resay():
    cases = [
        ('{"action":"final","reply":"好了"}', "final"),
        ('{"type":"final","answer":"x"}', "final"),
        ('{"tool":"shell.run","args":{"command":"ls"}}', "tool_call"),
        ('{"type":"final","content":"done",}', "final"),          # 尾逗号
        ("这是纯文本回答, 内容足够长, 直接当最终回答不用重说。", "final"),                                # 纯文本直接认
        (json.dumps({"type": "tool_call", "name": "shell.run",
                     "arguments": json.dumps({"command": "ls"})}), "tool_call"),
    ]
    for text, kind in cases:
        action, note = parse_action(text)
        assert action is not None and action.kind == kind, (text, note)
    # 歧义/未知仍拒绝, 不猜
    assert parse_action('{"type":"delete_everything"}')[0] is None
    assert parse_action('{"type":"final","content":"a"} '
                        '{"type":"final","content":"b"}')[0] is None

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
    """单渠道空响应自愈(短板①): 关思考重试+压缩上下文重试共 3 次
    仍空才失败, 不无限重试也不两次直接失败。"""
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=_resp(None, "length", "想" * 8000))

    prov = _provider(handler)
    with pytest.raises(errors.HarnessError) as ei:
        await prov.chat([{"role": "user", "content": "hi"}])
    assert ei.value.code == "MODEL_EMPTY_RESPONSE"
    assert len(calls) == 3
    assert ei.value.details["self_healed"] is True
    # 第三次换了打法: 压缩上下文提醒 + temperature=0
    assert calls[2]["temperature"] == 0
    assert "上一次回复为空" in calls[2]["messages"][-1]["content"]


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
    for pid, preset in PRESETS.items():
        # Groq/Z.AI 不接受 thinking 参数, 必须 auto 不发送(发了 400 白费调用)
        assert preset["thinking"] == ("auto" if pid in ("groq", "zai") else "disabled")
    assert PRESETS["groq"]["base_url"] == "https://api.groq.com/openai/v1"
    assert PRESETS["zai"]["model_name"] == "glm-4.7-flash"
    assert PRESETS["groq"]["max_tokens"] >= 8192  # 2048 会截断大文件工具调用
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


@pytest.mark.asyncio
async def test_orchestrator_fast_empty_retries_once(monkeypatch):
    """快速空回答(渠道抖动)执行器退避重试一次; 2026-12-29 Gemini
    12 连跑 2 次文件已写对却整任务报错。"""
    from learning_harness.harness.orchestrator import Orchestrator

    async def _no_sleep(_s):
        return None
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    class Flaky:
        def __init__(self):
            self.calls = 0
        async def chat(self, messages, overrides=None):
            self.calls += 1
            if self.calls == 1:
                raise errors.MODEL_EMPTY_RESPONSE("空回答")
            return {"content": "好了", "usage": {}, "model": "m",
                    "latency_ms": 1}

    cfg = HarnessConfig()
    orch = Orchestrator(cfg, provider=Flaky(), registry=None, policy=None,
                        on_event=lambda *a: None)
    from types import SimpleNamespace
    orch.budget = SimpleNamespace(model_calls=0, turns=1)
    out = await orch._call_model([{"role": "user", "content": "hi"}])
    assert out["content"] == "好了"
    assert orch.provider.calls == 2


def test_print_run_verdict_uses_checks(capsys):
    """error 状态 passed=None 但检查全过时, 显示 verified 而非
    「未提供验收标准」。"""
    from learning_harness.main import _print_run
    _print_run({"run_id": "r1", "status": "error", "passed": None,
                "turns": 2, "tool_calls": 1, "model_calls": 2,
                "latency_ms": 5000, "memory_injected": [],
                "checks": [{"name": "file_contains", "passed": True,
                            "detail": "ok"}],
                "artifacts": [], "error_code": "MODEL_EMPTY_RESPONSE",
                "reply": "", "reflection": {}})
    text = capsys.readouterr().out
    assert "verified_success" in text
    assert "未提供验收标准" not in text


def test_print_run_reflection_failure_is_loud(capsys):
    """首跑实测: 反思失败且无候选时必须明确说没学到+怎么办,
    不能只有一行小字让用户误以为学会了。"""
    from learning_harness.main import _print_run
    _print_run({"run_id": "r2", "status": "done", "passed": True,
                "turns": 2, "tool_calls": 1, "model_calls": 3,
                "latency_ms": 9000, "memory_injected": [],
                "checks": [{"name": "file_contains", "passed": True,
                            "detail": "ok"}],
                "artifacts": ["out.txt"], "error_code": None,
                "reply": "完成",
                "reflection": {"triggered": True, "learning_value": 0.8,
                               "proposals": [],
                               "error": "reflector call failed: MODEL_EMPTY_RESPONSE"}})
    text = capsys.readouterr().out
    assert "这次没有学到东西" in text
    assert "怎么办" in text

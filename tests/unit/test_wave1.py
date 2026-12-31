# -*- coding: utf-8 -*-
"""Wave1 测试: 故障转移链 / 思考模型适配 / hooks / 工具 allow-deny 配置面。"""
import asyncio

import pytest

from learning_harness.core import errors
from learning_harness.core.config import HarnessConfig, ProviderConfig
from learning_harness.harness.policy_engine import PolicyEngine
from learning_harness.harness.orchestrator import Orchestrator
from learning_harness.application.run_service import Harness
from learning_harness.providers.openai_compatible_chat import ChatProvider, FailoverChatProvider


def _pc(name, model="m"):
    return ProviderConfig(id=name, base_url="https://x.example/v1", api_key_env="K",
                          model_name=model)


class _StubProvider:
    def __init__(self, behaviors):
        self.behaviors = list(behaviors)
        self.calls = 0

    async def chat(self, messages, overrides=None):
        self.calls += 1
        b = self.behaviors.pop(0) if self.behaviors else "ok"
        if b == "ok":
            return {"content": "ok", "usage": {}, "model": "m", "latency_ms": 1}
        raise b


def test_failover_rotates_on_rate_limit():
    p1 = _StubProvider([errors.MODEL_RATE_LIMIT("429")])
    p2 = _StubProvider(["ok"])
    fp = FailoverChatProvider([_pc("a"), _pc("b")], provider_factory=lambda pc: {"a": p1, "b": p2}[pc.id])
    out = asyncio.run(fp.chat([{"role": "user", "content": "hi"}]))
    assert out["content"] == "ok"
    assert fp.last_used == "b" and p1.calls == 1 and p2.calls == 1


def test_failover_auth_error_switches_to_backup():
    # 2026-12-30 闭环补强: 首选 Key 过期而备用完好时应换渠道,
    # 旧行为直接报错让备用渠道形同虚设
    p1 = _StubProvider([errors.MODEL_AUTH_ERROR("401")])
    p2 = _StubProvider(["ok"])
    fp = FailoverChatProvider([_pc("a"), _pc("b")], provider_factory=lambda pc: {"a": p1, "b": p2}[pc.id])
    out = asyncio.run(fp.chat([]))
    assert out["content"] == "ok" and p2.calls == 1 and fp.last_used == "b"


def test_failover_exhausts_and_raises_last():
    ps = [_StubProvider([errors.MODEL_QUOTA_EXHAUSTED("429")]),
          _StubProvider([errors.MODEL_UNAVAILABLE("503")])]
    fp = FailoverChatProvider([_pc("a"), _pc("b")], provider_factory=lambda pc: ps.pop(0))
    with pytest.raises(errors.MODEL_UNAVAILABLE):
        asyncio.run(fp.chat([]))


def _patch_chat_response(monkeypatch, responses):
    seq = list(responses)
    made = []

    async def fake_post(self, endpoint, headers=None, json=None, **kw):
        made.append(json)
        item = seq.pop(0)
        status, payload = item
        return type("R", (), {"status_code": status, "text": "",
                              "json": lambda s: payload})()

    monkeypatch.setattr("httpx.AsyncClient.post", fake_post)
    return made


def test_thinking_model_retry_on_length_truncation(monkeypatch):
    pc = _pc("a")
    pc.max_tokens = 3000
    p = ChatProvider(pc)
    made = _patch_chat_response(monkeypatch, [
        (200, {"choices": [{"finish_reason": "length",
                            "message": {"role": "assistant", "content": ""}}],
               "usage": {"total_tokens": 1}, "model": "m"}),
        (200, {"choices": [{"finish_reason": "stop",
                            "message": {"role": "assistant", "content": '{"type":"final"}'}}],
               "usage": {"total_tokens": 2}, "model": "m"}),
    ])
    out = asyncio.run(p.chat([{"role": "user", "content": "q"}]))
    assert out["content"] == '{"type":"final"}'
    assert made[0]["max_tokens"] == 3000 and made[1]["max_tokens"] == 6000


def test_think_prefix_stripped(monkeypatch):
    pc = _pc("a")
    p = ChatProvider(pc)
    _patch_chat_response(monkeypatch, [
        (200, {"choices": [{"finish_reason": "stop",
                            "message": {"role": "assistant",
                                        "content": "<think>let me think</think>{\"type\":\"final\",\"content\":\"hi\"}"}}],
               "usage": {}, "model": "m"}),
    ])
    out = asyncio.run(p.chat([{"role": "user", "content": "q"}]))
    assert out["content"].startswith('{"type":"final"')


def test_hooks_pre_tool_blocks():
    cfg = HarnessConfig(hooks_pre_tool="exit 7", hooks_post_tool="")
    o = Orchestrator(cfg, provider=None, registry=None, policy=None, on_event=lambda *a: None)
    reason = o._run_hook("pre_tool", {"tool": "shell.run", "arguments": {"command": "x"}})
    assert reason and "7" in reason
    o2 = Orchestrator(HarnessConfig(hooks_pre_tool="exit 0"), provider=None, registry=None,
                      policy=None, on_event=lambda *a: None)
    assert o2._run_hook("pre_tool", {"tool": "x"}) is None
    o3 = Orchestrator(HarnessConfig(), provider=None, registry=None, policy=None,
                      on_event=lambda *a: None)
    assert o3._run_hook("pre_tool", {"tool": "x"}) is None


def test_config_tool_deny_wired(tmp_path):
    cfg = HarnessConfig(tool_deny=["shell.run"], providers=[_pc("a")])
    h = Harness(cfg)
    ws = tmp_path / "ws"
    ws.mkdir()
    pe = h._policy(h._registry(str(ws)), str(ws))
    assert pe.decide("shell.run", {"command": "echo hi"}).decision == "deny"
    assert pe.decide("workspace.read_file", {"path": "x.txt"}).decision != "deny"


def test_config_failover_flag(tmp_path):
    cfg = HarnessConfig(failover=True, providers=[_pc("a"), _pc("b")])
    h = Harness(cfg)
    assert isinstance(h.provider_factory(cfg.executor()), FailoverChatProvider)
    cfg2 = HarnessConfig(failover=False, providers=[_pc("a"), _pc("b")])
    h2 = Harness(cfg2)
    assert isinstance(h2.provider_factory(cfg2.executor()), ChatProvider)

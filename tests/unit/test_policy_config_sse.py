# -*- coding: utf-8 -*-
"""权限引擎 + 配置/密钥纪律 + SSE。"""
from __future__ import annotations

import json
import os

import httpx
import pytest

from learning_harness.core import errors
from learning_harness.core.config import (HarnessConfig, ProviderConfig, load_keys_env,
                                          normalize_base_url)
from learning_harness.core.schema import ProviderCapabilities
from learning_harness.harness.policy_engine import PolicyEngine
from learning_harness.providers.openai_compatible_chat import ChatProvider
from learning_harness.providers.sse import SSEStream

META = {"workspace.write_file": {"approval": "overwrite"},
        "workspace.read_file": {"approval": "never"}}


def engine(policy="dangerous", **kw):
    return PolicyEngine("C:/ws", policy, tool_meta=META, **kw)


def test_default_policy_reads_free_writes_to_new_file_free():
    assert engine().decide("workspace.read_file", {"path": "a"}).decision == "allow"
    assert engine().decide("workspace.write_file", {"path": "new.txt"}).decision == "allow"


def test_overwriting_existing_file_needs_approval(tmp_path):
    (tmp_path / "a.txt").write_text("x")
    pol = PolicyEngine(str(tmp_path), "dangerous", tool_meta=META)
    d = pol.decide("workspace.write_file", {"path": "a.txt", "content": "y"})
    assert d.decision == "approval_required" and d.needs_overwrite
    assert pol.decide("workspace.write_file", {"path": "a.txt", "overwrite": True}).decision \
        == "approval_required"


@pytest.mark.parametrize("policy,expected", [("all", "approval_required"), ("yolo", "allow")])
def test_policy_modes(tmp_path, policy, expected):
    pol = PolicyEngine(str(tmp_path), policy, tool_meta=META)
    assert pol.decide("workspace.read_file", {"path": "a"}).decision == expected


def test_allow_deny_lists_and_scope():
    assert engine(denied_tools=["calculator"]).decide("calculator", {}).decision == "deny"
    assert engine(allowed_tools=["calculator"]).decide("workspace.read_file", {}).decision == "deny"
    assert engine().decide("workspace.read_file", {"path": "../x"}).decision == "deny"


def test_dangerous_text_in_free_form_args_needs_approval():
    assert engine().decide("shell", {"command": "rm -rf /"}).decision == "approval_required"
    assert engine().decide("freehand.delegate_task",
                           {"prompt": "please git push origin main"}).decision == "approval_required"
    assert engine().decide("freehand.delegate_task", {"prompt": "add a readme"}).decision == "allow"


def test_unknown_policy_rejected():
    with pytest.raises(ValueError):
        PolicyEngine("C:/ws", "whatever")


# ── 配置与密钥 ──
def test_keys_env_load_reports_names_only_and_never_overrides(tmp_path, monkeypatch):
    keys = tmp_path / "keys.env"
    keys.write_text("# c\nFOO_KEY=foo-secret-value\nexport BAR_KEY='bar-secret'\n\nBAD LINE\n",
                    encoding="utf-8")
    monkeypatch.setenv("LEARNING_HARNESS_KEYS", str(keys))
    monkeypatch.setenv("BAR_KEY", "original")
    loaded = load_keys_env()
    assert loaded == ["FOO_KEY", "BAR_KEY"]                # 只返回变量名(文件提供的全部名字); 已存在的不覆盖
    assert os.environ["FOO_KEY"] == "foo-secret-value"
    assert os.environ["BAR_KEY"] == "original"
    assert not any("secret" in name for name in loaded)


def test_config_save_never_writes_key_and_redacts(tmp_path):
    cfg = HarnessConfig(workspace_root=str(tmp_path),
                        providers=[ProviderConfig(id="a", base_url="https://h/v1", model_name="m",
                                                  api_key="sk-plaintext-secret")])
    path = cfg.save(str(tmp_path / "config.json"))
    text = open(path, encoding="utf-8").read()
    assert "sk-plaintext-secret" not in text
    assert cfg.redacted()["providers"][0]["api_key"] == "***REDACTED***"
    assert json.dumps(cfg.redacted()).find("sk-plaintext-secret") == -1
    loaded = HarnessConfig.load(path)
    assert loaded.providers[0].resolved_api_key == ""


def test_key_resolved_from_env_at_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("MY_TOKEN", "env-secret")
    cfg = HarnessConfig(providers=[ProviderConfig(id="a", base_url="https://h", model_name="m",
                                                  api_key_env="MY_TOKEN")])
    path = cfg.save(str(tmp_path / "c.json"))
    assert "env-secret" not in open(path, encoding="utf-8").read()
    assert HarnessConfig.load(path).providers[0].resolved_api_key == "env-secret"


def test_config_rejects_bad_policy_and_ignores_unknown_keys(tmp_path):
    with pytest.raises(ValueError):
        HarnessConfig(approval_policy="anything-goes")
    path = tmp_path / "c.json"
    path.write_text('{"max_turns": 7, "totally_unknown": 1}', encoding="utf-8")
    assert HarnessConfig.load(str(path)).max_turns == 7


@pytest.mark.parametrize("raw,expected", [
    ("https://host/v1", "https://host/v1"), ("https://host", "https://host/v1"),
    ("https://host/v1/chat/completions", "https://host/v1"), ("https://host/v1/", "https://host/v1"),
    ("https://host/V1/", "https://host/V1"),
    ("https://proxy.example/custom/path", "https://proxy.example/custom/path"),
])
def test_normalize_base_url(raw, expected):
    assert normalize_base_url(raw) == expected


def test_normalize_base_url_does_not_double_version():
    # /custom/v1 已含版本段 → 不再追加
    assert normalize_base_url("https://p/custom/v1") == "https://p/custom/v1"


def _provider(**caps):
    return ProviderConfig(base_url="https://mock.test/v1", api_key="sk-test", model_name="m",
                          capabilities=ProviderCapabilities(**caps))


def test_capabilities_filter_request_params():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    import asyncio
    prov = _provider(supported_params=["max_tokens"], incompatible_params=["max_tokens"])
    asyncio.run(ChatProvider(prov, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
                .chat([{"role": "user", "content": "hi"}]))
    assert "temperature" not in seen["body"] and "max_tokens" not in seen["body"]
    assert seen["body"]["stream"] is False and "tools" not in seen["body"]


def test_cached_tokens_read_from_vendor_variants():
    import asyncio

    def run(usage):
        def handler(request):
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": usage})
        prov = _provider()
        return asyncio.run(ChatProvider(prov, client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler))).chat([{"role": "user", "content": "hi"}]))["usage"]

    assert run({"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                "prompt_cache_hit_tokens": 8})["cached_tokens"] == 8
    assert run({"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 4}})["cached_tokens"] == 4
    assert run({})["cached_tokens"] == "unknown"          # 缺失 → unknown, 不用估算冒充
    assert run({})["total_tokens"] == "unknown"


def test_error_details_never_contain_key_or_auth_header():
    import asyncio

    def handler(request):
        return httpx.Response(500, text="server exploded")

    prov = _provider()
    with pytest.raises(errors.MODEL_UNAVAILABLE) as ei:
        asyncio.run(ChatProvider(prov, client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler))).chat([{"role": "user", "content": "hi"}]))
    assert "sk-test" not in json.dumps(ei.value.to_dict())


def _chat_error(status, body):
    import asyncio

    def handler(request):
        if isinstance(body, str):
            return httpx.Response(status, text=body)
        return httpx.Response(status, json=body)

    with pytest.raises(errors.HarnessError) as ei:
        asyncio.run(ChatProvider(_provider(), client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler))).chat([{"role": "user", "content": "hi"}]))
    return ei.value


def test_free_tier_429_distinguishes_quota_from_rate_limit():
    """实测: ModelScope 额度用完时返回 429 + 'insufficient balance' —— 一律报成"限速"会让人白等。"""
    quota = _chat_error(429, {"error": {"message": "insufficient balance"}})
    assert quota.code == "MODEL_QUOTA_EXHAUSTED" and quota.retryable is False
    assert "insufficient balance" not in quota.message_safe and "重试也没用" in quota.message_safe  # 英文细节不进人话报错
    rate = _chat_error(429, {"error": {"message": "rate limit exceeded, retry later"}})
    assert rate.code == "MODEL_RATE_LIMIT" and rate.retryable is True
    assert _chat_error(429, "Too Many Requests").code == "MODEL_RATE_LIMIT"


def test_server_message_is_shown_but_never_the_key():
    # 0.14.0: 服务端英文技术细节不再拼进报错, 只给人话中文; key 更不能出现
    e = _chat_error(401, {"error": {"message": "bad key sk-test for this account"}})
    assert e.code == "MODEL_AUTH_ERROR" and "bad key" not in e.message_safe
    assert "Key" in e.message_safe
    assert "sk-test" not in e.message_safe and "sk-test" not in json.dumps(e.to_dict())


def _sse(chunks: bytes, status=200, **caps):
    async def run():
        transport = httpx.MockTransport(lambda r: httpx.Response(status, content=chunks))
        stream = SSEStream(_provider(**caps), [{"role": "user", "content": "hi"}],
                           client=httpx.AsyncClient(transport=transport))
        deltas = [d async for d in stream]
        return deltas, stream
    import asyncio
    return asyncio.run(run())


def test_sse_complete_and_truncated():
    body = (b'data: {"choices":[{"delta":{"content":"he"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"llo"}}]}\n\n'
            b'ignore: x\n\ndata: [DONE]\n\n')
    deltas, stream = _sse(body)
    assert "".join(deltas) == "hello" and stream.complete and not stream.error
    deltas, stream = _sse(body.replace(b"data: [DONE]\n\n", b""))   # 断流: 没看到 [DONE]
    assert deltas == ["he", "llo"] and not stream.complete and "without [DONE]" in stream.error


def test_sse_http_error_and_unsupported_provider():
    import asyncio
    with pytest.raises(errors.MODEL_AUTH_ERROR):
        _sse(b"", status=401)
    with pytest.raises(errors.MODEL_BAD_RESPONSE):
        _sse(b"", supports_streaming=False)

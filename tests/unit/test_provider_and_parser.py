# test_provider_and_parser.py — P0 协议合约测试(Mock) + P1 Action 解析测试
import json

import httpx
import pytest

from learning_harness.core import errors
from learning_harness.core.config import ProviderConfig, normalize_base_url
from learning_harness.providers.openai_compatible_chat import ChatProvider
from learning_harness.harness.action_parser import parse_action


def make_provider(handler) -> ChatProvider:
    p = ProviderConfig(base_url="https://mock.test/v1", api_key="sk-test", model_name="test-model")
    return ChatProvider(p, client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


# ── Base URL 规范化(v5 §10 必测用例) ──
@pytest.mark.parametrize("raw,expected", [
    ("https://host/v1", "https://host/v1"),
    ("https://host", "https://host/v1"),
    ("https://host/v1/chat/completions", "https://host/v1"),
    ("https://host/v1/", "https://host/v1"),
    ("https://proxy.example/custom/path", "https://proxy.example/custom/path"),
])
def test_normalize_base_url(raw, expected):
    assert normalize_base_url(raw) == expected


# ── 协议合约 ──
@pytest.mark.asyncio
async def test_chat_success():
    def handler(request):
        assert request.headers["Authorization"] == "Bearer sk-test"
        body = json.loads(request.content)
        assert body["messages"][0]["role"] == "user"
        assert "tools" not in body  # 不依赖原生 tool calling
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}],
                                          "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
    p = make_provider(handler)
    r = await p.chat([{"role": "user", "content": "hi"}])
    assert r["content"] == "ok"
    assert r["usage"]["total_tokens"] == 15  # usage 存在时不标 unknown


@pytest.mark.asyncio
async def test_chat_usage_missing_is_unknown():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": "x"}}]})
    p = make_provider(handler)
    r = await p.chat([{"role": "user", "content": "hi"}])
    assert r["usage"]["prompt_tokens"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,expected_err", [
    (401, errors.MODEL_AUTH_ERROR), (403, errors.MODEL_AUTH_ERROR),
    (429, errors.MODEL_RATE_LIMIT), (500, errors.MODEL_UNAVAILABLE),
    (404, errors.MODEL_BAD_RESPONSE),
])
async def test_chat_http_errors(status, expected_err):
    def handler(request):
        return httpx.Response(status, text="err")
    p = make_provider(handler)
    with pytest.raises(expected_err):
        await p.chat([{"role": "user", "content": "hi"}])


@pytest.mark.asyncio
async def test_api_key_not_in_error():
    def handler(request):
        return httpx.Response(500, text="err")
    p = make_provider(handler)
    with pytest.raises(errors.MODEL_UNAVAILABLE) as ei:
        await p.chat([{"role": "user", "content": "hi"}])
    assert "sk-test" not in str(ei.value)


@pytest.mark.asyncio
async def test_param_whitelist():
    captured = {}
    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    p = make_provider(handler)
    p.p.temperature = 0.7
    await p.chat([{"role": "user", "content": "hi"}], {"seed": 42, "unknown_param": True})
    assert captured["body"]["temperature"] == 0.7
    assert "seed" not in captured["body"]  # 白名单外参数被拒绝
    assert "thinking" not in captured["body"]  # auto(默认)=不发送, 渠道默认


@pytest.mark.asyncio
async def test_thinking_disabled_is_sent_even_with_legacy_whitelist():
    # 2026-12-19 青蛙网页实测: 思考型模型默认思考生成大文件超时断连,
    # 关闭思考后 33 秒成功。旧 config.json 的 param_whitelist 没有 thinking,
    # 显式配置的开关不能被旧白名单挡住。
    captured = {}
    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
    p = make_provider(handler)
    p.p.thinking = "disabled"
    await p.chat([{"role": "user", "content": "hi"}])
    assert captured["body"]["thinking"] == {"type": "disabled"}


def test_thinking_value_is_validated():
    with pytest.raises(Exception):
        ProviderConfig(base_url="https://mock.test/v1", model_name="m", thinking="off")
    assert ProviderConfig(base_url="https://mock.test/v1", model_name="m").thinking_param() is None
    assert ProviderConfig(base_url="https://mock.test/v1", model_name="m",
                          thinking="enabled").thinking_param() == {"type": "enabled"}


# ── Action Parser ──
def test_parse_tool_call():
    a, note = parse_action('{"type":"tool_call","name":"shell","arguments":{"command":"ls"},"reason":"r"}')
    assert a and a.kind == "tool_call" and a.name == "shell"


def test_parse_fenced_tool_call():
    a, note = parse_action('```json\n{"type":"final","content":"done"}\n```')
    assert a and a.kind == "final"


def test_parse_rejects_multiple_objects():
    a, note = parse_action('{"type":"final","content":"a"} {"type":"final","content":"b"}')
    assert a is None and note  # 单对象协议: 拒绝


def test_parse_rejects_unknown_type():
    a, note = parse_action('{"type":"delete_everything"}')
    assert a is None


def test_parse_rejects_non_object_arguments():
    a, note = parse_action('{"type":"tool_call","name":"shell","arguments":"ls"}')
    assert a is None


def test_parse_no_json_plain_text_is_final():
    # 容错(2026-12-22): 纯文本直接当最终回答, 不为格式让模型重说两轮
    a, note = parse_action("I think the answer is 42, because 6 times 7 equals 42.")
    assert a is not None and a.kind == "final" and "42" in a.content

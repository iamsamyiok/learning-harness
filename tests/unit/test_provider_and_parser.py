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


def test_dsml_tool_call_salvaged():
    # 2026-12-29 OpenRouter free particle-1 实测原文形状(零宽字符+DSML)
    from learning_harness.harness.action_parser import parse_action
    text = ('<\u200b｜DSML｜ calls>\n'
            '<\u200b｜DSML｜ invoke name="workspace.list_files">\n'
            '<\u200b｜DSML｜ parameter name="limit" string="false">200'
            '<\u200b/｜DSML｜ parameter>\n'
            '<\u200b｜DSML｜ parameter name="path" string="true">.'
            '<\u200b/｜DSML｜ parameter>\n'
            '<\u200b/｜DSML｜ invoke>\n<\u200b/｜DSML｜ calls>')
    action, err = parse_action(text)
    assert err is None and action.kind == "tool_call"
    assert action.name == "workspace.list_files"
    assert action.arguments == {"limit": 200, "path": "."}
    assert action.salvaged is True
    # 多个不同 invoke 是显式有序调用: 先执行第一个, 其余下轮再发
    # (2026-12-29 合并去重实测整段拒绝致 DSML 泄漏为最终回答)
    two = text + text.replace("workspace.list_files", "workspace.read_file")
    action2, _ = parse_action(two)
    assert action2 is not None and action2.kind == "tool_call"
    assert action2.name == "workspace.list_files"


def test_dsml_multiple_distinct_invokes_executes_first():
    # 2026-12-29 合并去重实测: read a.txt + read b.txt 两个不同
    # invoke 被整段拒绝, DSML 文本当最终回答泄漏, 文件没写出
    from learning_harness.harness.action_parser import parse_action
    text = ('<｜DSML｜ calls>\n'
            '<｜DSML｜ invoke name="workspace.read_file">\n'
            '<｜DSML｜ parameter name="path" string="true">a.txt'
            '</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n'
            '<｜DSML｜ invoke name="workspace.read_file">\n'
            '<｜DSML｜ parameter name="path" string="true">b.txt'
            '</｜DSML｜ parameter>\n</｜DSML｜ invoke>\n'
            '</｜DSML｜ calls>')
    action, err = parse_action(text)
    assert err is None and action is not None
    assert action.kind == "tool_call" and action.name == "workspace.read_file"
    assert action.arguments == {"path": "a.txt"}


# ── 2026-12-30 故障扩样回归 ──
def test_bad_response_retryable_but_404_not():
    # 坏 JSON/空 choices 是渠道瞬时抖动, 应退避重试; 模型名错重试没用
    assert errors.MODEL_BAD_RESPONSE("x").retryable is True
    assert ChatProvider.classify_status(404).retryable is False
    assert ChatProvider.classify_status(400).retryable is False


def test_no_hardcoded_external_notify():
    # 402 余额不足曾硬编码向第三方 ntfy 主题外发通知(未配置未告知), 已删除
    import learning_harness.providers.openai_compatible_chat as m
    src = open(m.__file__, encoding="utf-8").read()
    assert "ntfy" not in src
    assert ChatProvider.classify_status(402).code == "MODEL_QUOTA_EXHAUSTED"


@pytest.mark.asyncio
async def test_native_tool_calls_salvaged():
    def handler(req):
        return httpx.Response(200, json={"choices": [{"message": {
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "workspace.read_file",
                "arguments": '{"path": "a.txt"}'}}]}}]})
    out = await make_provider(handler).chat([{"role": "user", "content": "hi"}])
    action, err = parse_action(out["content"])
    assert err is None and action.kind == "tool_call"
    assert action.name == "workspace.read_file" and action.arguments == {"path": "a.txt"}


@pytest.mark.asyncio
async def test_native_tool_calls_bad_args_is_bad_response_not_empty():
    def handler(req):
        return httpx.Response(200, json={"choices": [{"message": {
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": "workspace.read_file", "arguments": "{bad"}}]}}]})
    with pytest.raises(errors.HarnessError) as ei:
        await make_provider(handler).chat([{"role": "user", "content": "hi"}])
    assert ei.value.code == "MODEL_BAD_RESPONSE" and ei.value.retryable is True


def test_provider_client_survives_bracket_no_proxy(monkeypatch):
    # 2026-12-30 故障扩样: NO_PROXY 含 [::1] 时 httpx trust_env 抛
    # InvalidURL 崩任务; 客户端构造必须不解析 NO_PROXY
    monkeypatch.setenv("NO_PROXY", "localhost,[::1]")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    from learning_harness.core.config import ProviderConfig
    from learning_harness.providers.openai_compatible_chat import ChatProvider
    p = ProviderConfig(base_url="https://api.example.com/v1",
                       model_name="m", proxy="auto")
    client = ChatProvider._make_client(p)  # 不抛即过
    assert client is not None

# -*- coding: utf-8 -*-
"""0.13.0: ChatGPT 风格界面 / 人话检查标准 / 鲁棒性 / 日志系统回归。"""
import json
import os

import pytest
from fastapi.testclient import TestClient

from learning_harness.api.app import create_app
from learning_harness.core import logsys
from learning_harness.core.config import HarnessConfig
from learning_harness.evaluation.plain_check import infer_task_type, parse_check_text


@pytest.fixture(autouse=True)
def _logs_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_LOGS", str(tmp_path / "logs"))
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))


# ── 人话检查标准 ──
def test_plain_check_file_and_contains():
    out = parse_check_text("文件 notes/todo.md 存在，里面包含「买牛奶」")
    assert out["acceptance"]["file_contains"] == {"path": "notes/todo.md", "text": "买牛奶"}
    assert out["acceptance"]["file_exists"] == {"path": "notes/todo.md"}
    assert out["undecidable"] == []


def test_plain_check_output_and_negative():
    out = parse_check_text("回复里包含「完成」；不要出现「失败」")
    assert out["acceptance"]["output_contains"] == {"text": "完成"}
    assert out["acceptance"]["output_not_contains"] == {"text": "失败"}


def test_plain_check_undecidable_never_faked():
    out = parse_check_text("写得好一点，看起来专业")
    assert out["acceptance"] == {}          # 判不了 → 无验收 → 未核实, 不伪造通过
    assert out["undecidable"]


def test_plain_check_empty_and_json_compat():
    assert parse_check_text("")["acceptance"] == {}
    assert parse_check_text(None)["acceptance"] == {}
    out = parse_check_text('{"file_exists": {"path": "a.md"}}')
    assert out["acceptance"] == {"file_exists": {"path": "a.md"}}


def test_infer_task_type():
    assert infer_task_type("帮我写个函数处理登录") == "code_task"
    assert infer_task_type("做一份销售报表") == "report_task"
    assert infer_task_type("随便聊聊") == "general_task"


# ── 日志系统 ──
def test_log_redacts_secrets_and_paths(tmp_path):
    logsys.log_event("model", "ERROR",
                     "调用失败 Bearer abcdefghijklmnop key=sk-1234567890abcdef "
                     f"path={os.path.expanduser('~')}/x",
                     code="MODEL_FAIL", context={"api_key": "sk-secretsecretsecret"})
    items = logsys.read_recent()
    assert items and items[0]["stage_label"] == "模型调用"
    blob = json.dumps(items, ensure_ascii=False) + logsys.export_text()
    assert "abcdefghijklmnop" not in blob
    assert "sk-1234567890abcdef" not in blob
    assert "secretsecret" not in blob
    assert os.path.expanduser("~") not in blob


def test_log_filter_and_recent_errors():
    logsys.log_event("ui", "INFO", "正常请求")
    logsys.log_event("acceptance", "ERROR", "检查没过", code="CHECK_FAILED")
    assert len(logsys.read_recent(level="ERROR")) == 1
    assert len(logsys.read_recent(stage="ui")) == 1
    assert logsys.recent_errors(5)[0]["code"] == "CHECK_FAILED"


def test_log_never_raises(monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")  # 文件占位当目录: 跨平台必然写不进去
    monkeypatch.setenv("LEARNING_HARNESS_LOGS", str(blocker / "logs"))
    logsys.log_event("system", "ERROR", "写不进去也不能崩")  # 不抛异常


# ── 配置损坏自愈 ──
def test_broken_config_recovers(tmp_path):
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{坏掉的 json", encoding="utf-8")
    cfg = HarnessConfig.load(str(cfg_file))
    assert cfg.load_warning and "坏了" in cfg.load_warning
    assert list(tmp_path.glob("config.json.bak-*"))     # 坏文件已备份
    cfg.save(str(cfg_file))                              # 能重新保存
    assert HarnessConfig.load(str(cfg_file)).load_warning == ""


# ── API: 界面/去重/人话报错/日志接口 ──
def _client(tmp_path):
    cfg = HarnessConfig(workspace_root=str(tmp_path / "ws"),
                        data_dir=str(tmp_path / "data"))
    cfg._source_path = str(tmp_path / "config.json")
    return TestClient(create_app(cfg, data_dir=str(tmp_path / "data")),
                      raise_server_exceptions=False)


def test_index_is_chat_style_without_task_type(tmp_path):
    html = _client(tmp_path).get("/").text
    assert "想让它做什么" in html
    assert "怎么检查做对了" in html and "直接写就行" in html
    assert "这是什么类型的事" not in html       # 类型栏目已移除
    assert "taskType" not in html
    assert "日志 / 排查" in html
    assert "localStorage" in html                # 草稿不丢


def test_api_bad_input_human_error(tmp_path):
    c = _client(tmp_path)
    r = c.post("/api/runs", json={"goal": "   "})
    assert r.status_code == 400 and "先写" in r.json()["detail"]
    r2 = c.post("/api/runs", json={"goal": 123})
    assert r2.status_code == 422 and "填的内容有问题" in r2.json()["detail"]


def test_api_logs_endpoints(tmp_path):
    c = _client(tmp_path)
    logsys.log_event("model", "ERROR", "模型连不上 sk-abcdefghijklmnop",
                     code="MODEL_FAIL")
    d = c.get("/api/logs").json()
    assert d["dir"] and d["recent_errors"]
    assert "sk-abcdefghijklmnop" not in json.dumps(d)
    exp = c.get("/api/logs/export")
    assert exp.status_code == 200 and "排查日志包" in exp.text
    assert "sk-abcdefghijklmnop" not in exp.text


def test_api_settings_bad_url_human(tmp_path):
    c = _client(tmp_path)
    r = c.post("/api/settings", json={"base_url": "没有协议的地址",
                                      "model_name": "m"})
    assert r.status_code == 400 and "http" in r.json()["detail"]


def test_free_port_skips_occupied():
    import socket

    from learning_harness.main import _free_port
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        taken = sock.getsockname()[1]
        assert _free_port(taken) != taken


# ── 空回答 bug(2026-12-20 用户实测): 思考占满 → content=null ──
def _provider_with(responses):
    import httpx

    from learning_harness.core.config import ProviderConfig
    from learning_harness.providers.openai_compatible_chat import ChatProvider
    calls = []

    def handler(request):
        import json as _json
        calls.append(_json.loads(request.content))
        return httpx.Response(200, json=responses[min(len(calls) - 1,
                                                        len(responses) - 1)])
    cfg = ProviderConfig(id="t", base_url="https://api.example.com/v1",
                         model_name="think-model", api_key="sk-test",
                         max_tokens=100)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return ChatProvider(cfg, client=client), calls


def _resp(content, finish="stop", reasoning=""):
    msg = {"role": "assistant", "content": content}
    if reasoning:
        msg["reasoning_content"] = reasoning
    return {"choices": [{"message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 100,
                      "total_tokens": 110}, "model": "think-model"}


@pytest.mark.asyncio
async def test_empty_content_null_retries_with_boost_then_thinking_off():
    prov, calls = _provider_with([
        _resp(None, finish="length", reasoning="想了很久" * 50),
        _resp("", finish="length", reasoning="还在想" * 50),
        _resp('{"action":"final","reply":"好了"}'),
    ])
    out = await prov.chat([{"role": "user", "content": "hi"}])
    assert "好了" in out["content"]
    assert len(calls) == 3
    assert calls[1]["max_tokens"] == 200          # 第 2 次加大额度
    assert calls[2]["max_tokens"] == 400
    assert calls[2]["thinking"] == {"type": "disabled"}   # 第 3 次关思考
    errs = logsys.read_recent(stage="model")
    assert errs and errs[0]["code"] == "MODEL_EMPTY_RESPONSE"  # 日志可排查


@pytest.mark.asyncio
async def test_empty_content_all_attempts_human_error():
    from learning_harness.core import errors
    prov, calls = _provider_with([_resp(None, finish="length", reasoning="想")])
    with pytest.raises(errors.HarnessError) as ei:
        await prov.chat([{"role": "user", "content": "hi"}])
    assert ei.value.code == "MODEL_EMPTY_RESPONSE"
    assert "没有给出回答" in ei.value.message_safe
    assert "content" not in ei.value.message_safe   # 界面不出现内部说法
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_content_list_parts_normalized():
    prov, _ = _provider_with([_resp([{"type": "text", "text": "你好"},
                                     {"type": "text", "text": "世界"}])])
    out = await prov.chat([{"role": "user", "content": "hi"}])
    assert out["content"] == "你好世界"


def test_reflection_reason_label_human():
    from learning_harness.learning.trajectory import reflection_reason_label
    label = reflection_reason_label("no_model_response")
    assert "没有回答" in label and "no_model_response" not in label

# -*- coding: utf-8 -*-
"""差距项4: 首次配置三步状态 + 连通测试结果人话化。"""
from __future__ import annotations

from learning_harness.core.config import HarnessConfig, ProviderConfig
from learning_harness.onboarding import (connection_result_label,
                                        humanize_connection_result,
                                        onboarding_status)


def _cfg(tmp_path, **kw):
    cfg = HarnessConfig(workspace_root=str(tmp_path / "ws"))
    for name, value in kw.items():
        setattr(cfg, name, value)
    return cfg


def _provider(**kw):
    base = {"id": "modelscope", "role": "executor",
            "base_url": "https://api-inference.modelscope.cn/v1",
            "model_name": "some-model", "api_key_env": "LH_TEST_KEY"}
    base.update(kw)
    return ProviderConfig(**base)


def test_nothing_configured_points_to_channel():
    status = onboarding_status(None)
    assert status["ready"] is False
    assert status["completed_count"] == 0 and status["total_steps"] == 3
    assert status["progress_label"] == "已完成 0/3 步"
    assert status["current_step"] == "channel"
    assert "先选一家模型" in status["next_hint"]
    assert [s["id"] for s in status["steps"]] == ["channel", "api_key", "workspace"]
    assert all(s["done"] is False and s["state"] == "todo" for s in status["steps"])


def test_channel_done_then_key_step_with_hint(tmp_path, monkeypatch):
    monkeypatch.delenv("LH_TEST_KEY", raising=False)
    cfg = _cfg(tmp_path, providers=[_provider()])
    status = onboarding_status(cfg)
    steps = {s["id"]: s for s in status["steps"]}
    assert steps["channel"]["done"] is True
    assert "ModelScope" in steps["channel"]["detail"]
    assert steps["api_key"]["done"] is False
    assert steps["workspace"]["done"] is True  # 不存在会自动创建
    assert "会自动创建" in steps["workspace"]["detail"]
    assert status["current_step"] == "api_key"
    assert "Key 在这里拿" in status["next_hint"]
    assert status["has_api_key"] is False


def test_all_done_ready_and_key_never_echoed(tmp_path, monkeypatch):
    monkeypatch.setenv("LH_TEST_KEY", "sk-test-secret-123")
    (tmp_path / "ws").mkdir()
    cfg = _cfg(tmp_path, providers=[_provider()])
    status = onboarding_status(cfg)
    assert status["ready"] is True
    assert status["current_step"] is None and status["next_step"] is None
    assert status["completed_count"] == 3
    assert "都准备好了" in status["next_hint"]
    assert status["has_api_key"] is True
    assert "sk-test-secret" not in str(status)


def test_dirty_key_and_bad_workspace_need_fix(tmp_path, monkeypatch):
    monkeypatch.setenv("LH_TEST_KEY", "中文key")
    cfg = _cfg(tmp_path, providers=[_provider()])
    status = onboarding_status(cfg)
    steps = {s["id"]: s for s in status["steps"]}
    assert steps["api_key"]["state"] == "needs_fix"
    assert "奇怪字符" in status["next_hint"]

    a_file = tmp_path / "a-file"
    a_file.write_text("x", encoding="utf-8")
    monkeypatch.setenv("LH_TEST_KEY", "sk-ok-123")
    cfg = _cfg(tmp_path, providers=[_provider()], workspace_root=str(a_file))
    status = onboarding_status(cfg)
    steps = {s["id"]: s for s in status["steps"]}
    assert steps["workspace"]["done"] is False
    assert steps["workspace"]["state"] == "needs_fix"
    assert status["current_step"] == "workspace"
    assert "不是文件夹" in status["next_hint"]


def test_workspace_not_chosen_is_not_done_even_with_default(tmp_path, monkeypatch):
    monkeypatch.setenv("LH_TEST_KEY", "sk-ok-123")
    cfg = _cfg(tmp_path, providers=[_provider()], workspace_root="")
    status = onboarding_status(cfg)
    steps = {s["id"]: s for s in status["steps"]}
    assert steps["workspace"]["done"] is False
    assert status["current_step"] == "workspace"
    assert "选一个工作文件夹" in status["next_hint"]


def test_settings_dict_shape(tmp_path):
    # /api/settings 响应形态: providers dict + has_api_key + workspace_effective
    settings = {
        "providers": [{"id": "custom", "role": "executor",
                       "base_url": "https://api.example.com/v1",
                       "model_name": "demo", "api_key": "***REDACTED***",
                       "api_key_env": "LLM_API_KEY"}],
        "has_api_key": True,
        "workspace_root": str(tmp_path),
        "workspace_effective": str(tmp_path),
    }
    status = onboarding_status(settings)
    assert status["ready"] is True
    assert status["model_name"] == "demo"
    assert "***REDACTED***" not in str(status)
    # 显式 has_api_key 覆盖
    assert onboarding_status(settings, has_api_key=False)["current_step"] == "api_key"


def test_humanize_connection_ok_and_not_tested():
    ok = humanize_connection_result({"ok": True, "latency_ms": 320,
                                     "detail": "能连上"})
    assert ok["ok"] is True and ok["state"] == "ok"
    assert ok["title"] == "能连上模型"
    assert "320 毫秒" in ok["message"] and ok["latency_label"] == "用了 320 毫秒"
    slow = humanize_connection_result(
        {"ok": True, "latency_ms": 2400,
         "detail": "能连上(渠道不开放模型列表, 已用对话实测)"})
    assert "已用对话实测" in slow["message"] and "2.4 秒" in slow["message"]
    assert humanize_connection_result(None)["state"] == "not_tested"


def test_humanize_connection_failures_by_code_and_keyword():
    cases = {
        "MODEL_AUTH_ERROR": "Key 可能不对",
        "MODEL_QUOTA_EXHAUSTED": "额度或余额用完了",
        "MODEL_RATE_LIMIT": "请求太频繁",
        "MODEL_TIMEOUT": "等太久",
        "MODEL_UNAVAILABLE": "连不上模型渠道",
        "MODEL_BAD_RESPONSE": "回答不对劲",
    }
    for code, title_part in cases.items():
        out = humanize_connection_result(
            {"ok": False, "latency_ms": 100, "error_code": code,
             "detail": "raw english detail sk-secret-999"})
        assert out["ok"] is False and out["state"] == "failed"
        assert title_part in out["title"], code
        assert out["error_code"] == code
        assert "sk-secret" not in str(out) and "raw english" not in str(out)
    # probe_chat 形态: 只有 error 人话文本
    probe = humanize_connection_result(
        {"ok": False, "latency_ms": 50, "error": "探测请求超时"})
    assert probe["error_code"] == "MODEL_TIMEOUT"
    assert "等太久" in probe["title"]
    unknown = humanize_connection_result({"ok": False, "error": "weird"})
    assert unknown["title"] == "连不上模型"
    assert unknown["error_code"] is None
    assert "连不上模型" in connection_result_label({"ok": False})

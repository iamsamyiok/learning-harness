# -*- coding: utf-8 -*-
"""serve 自动开浏览器 + 网页设置 + 界面说人话(2026-12-19 用户反馈)。"""
import json
import os

from fastapi.testclient import TestClient

from learning_harness import main as cli
from learning_harness.api.app import create_app
from learning_harness.core.config import HarnessConfig


def test_serve_opens_browser_by_default(monkeypatch, tmp_path):
    opened, served = [], {}
    monkeypatch.setattr(cli, "_open_browser", lambda url: opened.append(url))

    class FakeTimer:
        def __init__(self, delay, fn, args=()):
            self.fn, self.args = fn, args

        def start(self):
            self.fn(*self.args)

    monkeypatch.setattr("threading.Timer", FakeTimer)
    import uvicorn
    monkeypatch.setattr(uvicorn, "run",
                        lambda app, host, port, log_level: served.update(host=host, port=port))

    class Args:
        config = str(tmp_path / "config.json")
        workspace = str(tmp_path)
        lang = "zh"
        port = 8765
        no_open = False

    cli.cmd_serve(Args())
    assert opened == ["http://127.0.0.1:8765"]
    assert served == {"host": "127.0.0.1", "port": 8765}


def test_serve_no_open_and_browser_failure(monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(cli, "_open_browser", lambda url: opened.append(url))
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)

    class Args:
        config = str(tmp_path / "config.json")
        workspace = str(tmp_path)
        lang = "zh"
        port = 9999
        no_open = True

    cli.cmd_serve(Args())
    assert opened == []
    # 浏览器打不开不崩溃
    monkeypatch.setattr("webbrowser.open", lambda url: (_ for _ in ()).throw(OSError("no")))
    cli._open_browser("http://127.0.0.1:8765")


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    cfg = HarnessConfig(workspace_root=str(tmp_path))
    cfg.save(str(tmp_path / "config.json"))
    app = create_app(cfg, data_dir=str(tmp_path / "data"))
    return TestClient(app), cfg


def test_web_settings_save_key_without_leaking(tmp_path, monkeypatch):
    c, cfg = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={
        "preset": "custom", "base_url": "https://api.example.com/v1",
        "model_name": "demo-model", "api_key": "sk-secret-123",
        "thinking": "disabled", "memory_embedding": "siliconflow",
        "embedding_api_key": "sk-emb-456", "language": "zh"})
    assert r.status_code == 200, r.text
    assert "sk-secret-123" not in r.text and "sk-emb-456" not in r.text
    assert r.json()["has_api_key"] is True
    # 配置文件不含密钥, keys.env 含且权限收紧
    assert "sk-secret" not in (tmp_path / "config.json").read_text(encoding="utf-8")
    keys = (tmp_path / "keys.env").read_text(encoding="utf-8")
    assert "LLM_API_KEY=sk-secret-123" in keys
    assert "SILICONFLOW_API_KEY=sk-emb-456" in keys
    # 正在运行的服务立刻生效
    s = c.get("/api/settings").json()
    assert s["providers"][0]["model_name"] == "demo-model"
    assert s["providers"][0]["thinking"] == "disabled"
    assert s["memory_embedding"] == "siliconflow"
    assert s["has_api_key"] and s["has_embedding_api_key"]
    assert "sk-secret" not in json.dumps(s)
    # 留空 Key 不覆盖已保存的
    r2 = c.post("/api/settings", json={"preset": "custom",
                                       "base_url": "https://api.example.com/v1",
                                       "model_name": "demo-2"})
    assert r2.status_code == 200 and os.environ["LLM_API_KEY"] == "sk-secret-123"


def test_web_settings_rejects_dirty_key(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={"preset": "custom",
                                      "base_url": "https://api.example.com/v1",
                                      "model_name": "m", "api_key": "中文key"})
    assert r.status_code == 400
    assert not (tmp_path / "keys.env").exists()


def test_ui_plain_language_and_settings_form(tmp_path, monkeypatch):
    c, _ = _client(tmp_path, monkeypatch)
    page = c.get("/").text
    for text in ("新对话", "想让它做什么", "它学到的东西", "学习情况", "设置",
                 "日志 / 排查", "用哪家的模型", "保存设置", "不用去黑窗口"):
        assert text in page
    for jargon in ("verified_success", "学习候选", "记忆库", "学习仪表盘",
                   "注入已发布的记忆", "确定性验收通过率"):
        assert jargon not in page

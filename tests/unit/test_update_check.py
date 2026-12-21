# -*- coding: utf-8 -*-
"""界面版本更新(0.15.1): 检查/一键更新/备份/无网络静默。"""
import os

from fastapi.testclient import TestClient

from learning_harness.api.app import create_app
from learning_harness.core import update as upd
from learning_harness.core.config import HarnessConfig


def test_parse_version():
    assert upd.parse_version("0.15.1") > upd.parse_version("0.15.0")
    assert upd.parse_version("1.0") > upd.parse_version("0.99.9")
    assert upd.parse_version("") == (0,)


def test_check_update_available():
    out = upd.check_update("0.15.0", fetcher=lambda: {
        "info": {"version": "0.16.0", "summary": "新功能"}})
    assert out["ok"] and out["update_available"]
    assert out["latest_version"] == "0.16.0" and "新功能" in out["notes"]


def test_check_update_latest():
    out = upd.check_update("0.15.1", fetcher=lambda: {
        "info": {"version": "0.15.1", "summary": ""}})
    assert out["ok"] and not out["update_available"]


def test_check_update_offline_silent():
    def boom():
        raise OSError("no network")
    out = upd.check_update("0.15.1", fetcher=boom)
    assert not out["ok"] and not out["update_available"]
    assert "不影响使用" in out["message"]


def test_apply_update_fixed_command_and_backup(tmp_path):
    home = tmp_path / "home"; data = tmp_path / "data"
    home.mkdir(); data.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    (data / "memory.db").write_bytes(b"db")
    seen = {}
    def runner(cmd):
        seen["cmd"] = cmd
        return 0, "Successfully installed learning-harness-0.16.0"
    out = upd.apply_update(str(home), str(data), runner=runner)
    assert out["ok"] and "重启" in out["message"] or "重新运行" in out["message"]
    assert seen["cmd"][1:] == ["-m", "pip", "install", "-U", "learning-harness",
                                "--index-url", "https://pypi.org/simple"]
    assert os.path.isfile(os.path.join(out["backup_dir"], "config.json"))
    assert os.path.isfile(os.path.join(out["backup_dir"], "memory.db"))


def test_apply_update_failure_human(tmp_path):
    out = upd.apply_update(str(tmp_path), str(tmp_path),
                           runner=lambda cmd: (1, "ERROR network"))
    assert not out["ok"] and "pip install -U learning-harness" in out["message"]


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")
    cfg = HarnessConfig(workspace_root=str(tmp_path))
    cfg.save(str(tmp_path / "config.json"))
    return TestClient(create_app(cfg, data_dir=str(tmp_path / "data"))), cfg


def test_update_api_and_settings_toggle(tmp_path, monkeypatch):
    c, cfg = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(upd, "_fetch_pypi", lambda timeout_s=5.0: {
        "info": {"version": "99.0.0", "summary": "大更新"}})
    r = c.get("/api/update/check?force=true")
    assert r.status_code == 200 and r.json()["update_available"]
    assert r.json()["current_version"]
    s = c.get("/api/settings").json()
    assert s["version"] and s["auto_check_update"] is True
    r = c.post("/api/settings", json={"auto_check_update": False})
    assert r.status_code == 200 and r.json()["auto_check_update"] is False
    assert cfg.auto_check_update is False
    html = c.get("/").text
    assert "版本更新" in html and "立即更新" in html and "sideVersion" in html

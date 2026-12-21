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
    c.close()  # Windows 防锁文件 tmp 清理失败


def test_backup_survives_locked_file(tmp_path, monkeypatch):
    """Windows sharing violation: copy2 先抛 PermissionError, 重试后成功。"""
    import shutil as _sh
    home = tmp_path / "home"; data = tmp_path / "data"
    home.mkdir(); data.mkdir()
    (data / "memory.db").write_bytes(b"db")
    (data / "memory.db-wal").write_bytes(b"wal")
    real_copy2 = _sh.copy2
    calls = {"n": 0}
    def flaky(src, dst, *a, **k):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "sharing violation")
        return real_copy2(src, dst, *a, **k)
    # 只换 update 模块的 shutil 引用, 不动全局 shutil(防污染其他线程)
    import types
    monkeypatch.setattr(upd, "shutil", types.SimpleNamespace(
        copy2=flaky, copyfile=_sh.copyfile))
    out = upd.apply_update(str(home), str(data), runner=lambda cmd: (0, "ok"))
    assert out["ok"]
    assert os.path.isfile(os.path.join(out["backup_dir"], "memory.db"))
    assert os.path.isfile(os.path.join(out["backup_dir"], "memory.db-wal"))


def test_backup_same_second_unique_dirs(tmp_path, monkeypatch):
    """同秒两次备份目录不撞。Windows 系统时钟约 15ms 一跳, 同 tick 内
    time_ns 完全相同, 唯一化不能靠时钟微秒段, 必须靠 uuid。"""
    # 只换 update 模块的 time 引用, 不动全局 time(防污染其他线程)
    import time as _time
    import types
    monkeypatch.setattr(upd, "time", types.SimpleNamespace(
        time_ns=lambda: 123456789, strftime=lambda fmt: "20261221-090000",
        sleep=_time.sleep))
    d1 = upd._backup_before_update(str(tmp_path), str(tmp_path), None)
    d2 = upd._backup_before_update(str(tmp_path), str(tmp_path), None)
    assert d1 != d2 and os.path.isdir(d1) and os.path.isdir(d2)


def test_default_runner_utf8_encoding(monkeypatch):
    """pip 输出按 utf-8 解码, Windows cp1252/cp936 不崩。"""
    seen = {}
    class P:
        returncode = 0
        stdout = "ok"
        stderr = ""
    def fake_run(cmd, **kw):
        seen.update(kw)
        return P()
    import subprocess as _sp
    import types
    monkeypatch.setattr(upd, "subprocess", types.SimpleNamespace(
        run=fake_run, TimeoutExpired=_sp.TimeoutExpired,
        CREATE_NO_WINDOW=getattr(_sp, "CREATE_NO_WINDOW", 0)))
    code, out = upd._default_runner(["python", "-m", "pip"])
    assert code == 0 and out == "ok"
    assert seen.get("encoding") == "utf-8" and seen.get("errors") == "replace"


def test_suite_disables_auto_update_thread():
    """conftest 全局禁用自动检查线程, 套件零网络不真连 PyPI。"""
    assert os.environ.get("LEARNING_HARNESS_NO_UPDATE_CHECK") == "1"

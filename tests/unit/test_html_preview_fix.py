# -*- coding: utf-8 -*-
"""0.14.1: 生成 HTML 打不开修复(用户实测 http.server 卡 138 秒)。"""
import time

import pytest
from fastapi.testclient import TestClient

from learning_harness.api.app import create_app
from learning_harness.core.config import HarnessConfig
from learning_harness.harness.orchestrator import EXECUTOR_SYSTEM_PROMPT
from learning_harness.learning.reflector import REFLECTOR_SYSTEM
from learning_harness.tools.shell import run as shell_run
from learning_harness.tools.workspace import ToolError


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    cfg = HarnessConfig(workspace_root=str(tmp_path))
    cfg.save(str(tmp_path / "config.json"))
    return TestClient(create_app(cfg, data_dir=str(tmp_path / "data")))


def test_preview_html_ok_content_type_and_csp(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("<h1>你好</h1>", encoding="utf-8")
    c = _client(tmp_path, monkeypatch)
    r = c.get("/preview/index.html")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]
    assert "sandbox" in r.headers["content-security-policy"]
    assert "你好" in r.text


def test_preview_blocks_traversal_and_missing(tmp_path, monkeypatch):
    (tmp_path.parent / "secret-outside.txt").write_text("x", encoding="utf-8")
    c = _client(tmp_path, monkeypatch)
    assert c.get("/preview/../secret-outside.txt").status_code == 404
    assert c.get("/preview/%2e%2e/secret-outside.txt").status_code == 404
    assert c.get("/preview/nope.html").status_code == 404


def test_long_running_server_command_blocked_fast(tmp_path):
    for cmd in ("python3 -m http.server 8000", "python -m http.server 8000",
                "uvicorn app:app", "npm run dev"):
        started = time.monotonic()
        with pytest.raises(ToolError) as e:
            shell_run(str(tmp_path), {"command": cmd})
        assert time.monotonic() - started < 20  # 拦截应立即返回; Windows 慢机放宽
        assert "预览链接" in str(e.value)


def test_shell_timeout_kills_and_reports(tmp_path):
    started = time.monotonic()
    out = shell_run(str(tmp_path),
                    {"command": "python3 -c \"import time; time.sleep(30)\"",
                     "timeout_s": 1})
    assert time.monotonic() - started < 30  # taskkill 进程树在 Windows 上可慢数秒
    assert "已自动终止" in out and "没有残留进程" in out


def test_prompt_tells_model_preview_link_not_server():
    assert "AUTOMATICALLY opens the preview" in EXECUTOR_SYSTEM_PROMPT
    assert "NEVER start a web server" in EXECUTOR_SYSTEM_PROMPT
    assert "no browser" in EXECUTOR_SYSTEM_PROMPT


def test_reflector_chinese_titles():
    assert "SAME language as the user's goal" in REFLECTOR_SYSTEM


def test_workspace_trust_zone_no_confirmation(tmp_path):
    from learning_harness.harness.policy_engine import PolicyEngine
    from learning_harness.tools.registry import ToolRegistry
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    reg = ToolRegistry(str(tmp_path))
    meta = {t["name"]: {"approval": t["approval"]} for t in reg.specs()}
    pe = PolicyEngine(str(tmp_path), "dangerous", tool_meta=meta)
    # 区内写/覆盖/删/命令: 放行不确认
    assert pe.decide("workspace.write_file", {"path": "a.txt", "content": "y"}).decision == "allow"
    assert pe.decide("workspace.delete_file", {"path": "a.txt"}).decision == "allow"
    assert pe.decide("shell.run", {"command": "echo hi && rm a.txt"}).decision == "allow"
    # 区外: 拦截; 系统级: 拦截; 对外发布: 确认
    assert pe.decide("workspace.write_file", {"path": "../x.txt", "content": "y"}).decision == "deny"
    assert pe.decide("shell.run", {"command": "shutdown -h now"}).decision == "deny"
    assert pe.decide("shell.run", {"command": "mkfs.ext4 /dev/sda"}).decision == "deny"
    assert pe.decide("shell.run", {"command": "git push origin main"}).decision == "approval_required"
    assert pe.decide("shell.run", {"command": "cat ../secret"}).decision == "approval_required"


def test_delete_file_with_backup(tmp_path):
    from learning_harness.tools.workspace import delete_file
    (tmp_path / "gone.txt").write_text("bye", encoding="utf-8")
    out = delete_file(str(tmp_path), {"path": "gone.txt",
                                      "_ctx": {"backup_dir": str(tmp_path / "bk")}})
    assert not (tmp_path / "gone.txt").exists()
    assert "deleted" in out
    assert list((tmp_path / "bk").rglob("*gone.txt"))


def test_settings_workspace_effective_and_autocreate(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    s = c.get("/api/settings").json()
    assert s["workspace_effective"] == str(tmp_path.resolve())
    new_ws = tmp_path / "new-folder"
    r = c.post("/api/settings", json={
        "preset": "custom", "base_url": "https://api.example.com/v1",
        "model_name": "demo", "workspace_root": str(new_ws)})
    assert r.status_code == 200, r.text
    assert new_ws.is_dir()
    assert r.json()["workspace_effective"] == str(new_ws.resolve())


def test_preview_full_width_persists_across_restart(tmp_path, monkeypatch):
    """0.18.2: 全宽选择存本地配置, 重启(新 app 实例)后保留。"""
    c = _client(tmp_path, monkeypatch)
    assert c.get("/api/settings").json()["preview_full_width"] is False
    r = c.post("/api/settings", json={"preview_full_width": True})
    assert r.status_code == 200 and r.json()["preview_full_width"] is True
    # 配置文件落盘且不含 Key 类字段
    saved = (tmp_path / "config.json").read_text(encoding="utf-8")
    assert '"preview_full_width": true' in saved
    # 模拟重启: 重新加载配置建新 app
    cfg2 = HarnessConfig.load(str(tmp_path / "config.json"))
    assert cfg2.preview_full_width is True
    c2 = TestClient(create_app(cfg2, data_dir=str(tmp_path / "data")))
    assert c2.get("/api/settings").json()["preview_full_width"] is True
    # 关掉同样持久化
    assert c2.post("/api/settings",
                   json={"preview_full_width": False}).json()["preview_full_width"] is False
    assert HarnessConfig.load(
        str(tmp_path / "config.json")).preview_full_width is False


def test_preview_panel_full_width_ui(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    html = c.get("/").text
    for marker in ("previewPanel", "previewWidthBtn", "全宽", "恢复宽度",
                   "togglePreviewWidth", "openPreview", "preview_full_width",
                   "新窗口打开", "renderMd"):
        assert marker in html, marker
    assert "#previewPanel.full{width:100vw}" in html

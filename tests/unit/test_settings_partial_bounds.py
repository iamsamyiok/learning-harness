# -*- coding: utf-8 -*-
"""settings 部分保存与边界(2026-12-30 B 面探针真洞回归)。

实测真洞: 首次配置只选工作文件夹/语言被误报「请填写模型接口地址」;
工作区可设为磁盘根目录 /(信任区边界失效); javascript: 嵌入地址与
10 万字模型名原样落盘; 校验失败仍污染内存配置。
"""
from fastapi.testclient import TestClient

from learning_harness.api.app import create_app

BASE = {"preset": "custom", "base_url": "https://example.com/v1",
        "model_name": "m"}


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    return TestClient(create_app(), raise_server_exceptions=False)


def test_partial_save_workspace_before_model(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={"workspace_root": str(tmp_path / "ws")})
    assert r.status_code == 200, r.text
    assert c.get("/api/settings").json()["workspace_root"] == str(tmp_path / "ws")
    r = c.post("/api/settings", json={"language": "en"})
    assert r.status_code == 200, r.text
    assert c.get("/api/settings").json()["language"] == "en"


def test_workspace_root_and_file_rejected(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={**BASE, "workspace_root": "/"})
    assert r.status_code == 400 and "根目录" in r.text
    f = tmp_path / "afile"
    f.write_text("x")
    r = c.post("/api/settings", json={**BASE, "workspace_root": str(f)})
    assert r.status_code == 400 and "是个文件" in r.text


def test_embedding_and_model_bounds(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={
        **BASE, "memory_embedding": "remote",
        "memory_embedding_base_url": "javascript:alert(1)"})
    assert r.status_code == 400
    r = c.post("/api/settings", json={
        **BASE, "memory_embedding_model": "x" * 100000})
    assert r.status_code == 400
    r = c.post("/api/settings", json={**BASE, "model_name": "x" * 5000})
    assert r.status_code == 400
    r = c.post("/api/settings", json={**BASE, "language": "fr"})
    assert r.status_code == 400


def test_failed_validation_does_not_pollute_config(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/settings", json={
        **BASE, "memory_embedding": "remote",
        "memory_embedding_base_url": "javascript:x"})
    assert r.status_code == 400
    assert c.post("/api/settings", json=BASE).status_code == 200
    s = c.get("/api/settings").json()
    assert s["memory_embedding"] == "hash"  # 失败那次的 remote 没被顺带保存

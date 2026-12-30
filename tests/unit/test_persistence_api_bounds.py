# -*- coding: utf-8 -*-
"""第70轮探针回归: 新版备份恢复砖库 / 损坏库报错 / API 请求体无界。"""
import os
import shutil
import sqlite3

import pytest

from learning_harness.core import errors
from learning_harness.persistence.backup import BackupManager, verify_backup
from learning_harness.persistence.database import Database, MIGRATIONS


def test_verify_backup_rejects_newer_schema(tmp_path):
    db = Database(str(tmp_path / "cur.db"))
    bm = BackupManager(db, str(tmp_path / "bk"))
    info = bm.backup()
    newer = str(tmp_path / "newer.db")
    shutil.copy2(info["path"], newer)
    conn = sqlite3.connect(newer)
    conn.execute(
        "INSERT INTO schema_migrations(version, applied_at) "
        "VALUES(?, datetime('now'))", (len(MIGRATIONS) + 5,))
    conn.commit()
    conn.close()
    with pytest.raises(errors.HarnessError):
        verify_backup(newer)
    # 恢复被拒后当前库仍可用, 不留关闭状态
    with pytest.raises(errors.HarnessError):
        bm.restore(newer)
    db.execute("INSERT INTO tasks(id, goal, created_at) "
               "VALUES('t1', 'keep', datetime('now'))")
    assert db.query("SELECT goal FROM tasks WHERE id='t1'")[0][0] == "keep"
    db.close()


def test_corrupt_database_human_error(tmp_path):
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    with pytest.raises(RuntimeError, match="数据库文件损坏"):
        Database(str(bad))


def test_redact_deep_nesting_no_crash():
    from learning_harness.persistence.export import redact

    deep = '{"a":' * 3000 + "1" + "}" * 3000
    out = redact(deep)
    assert isinstance(out, str) and len(out) < len(deep)
    nested = 1
    for _ in range(3000):
        nested = [nested]
    assert redact(nested) is not None
    # 正常脱敏不受影响
    assert "sk-" not in redact({"api_key": "sk-1234567890abcdef"}).__repr__()


def test_api_concurrent_duplicate_request_id(tmp_path, monkeypatch):
    """同 client_request_id 并发提交只执行一次, 后到者 409 不重放副作用。"""
    import asyncio
    import json as _json
    import threading

    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))
    from fastapi.testclient import TestClient

    from learning_harness.api.app import create_app
    from learning_harness.core.config import HarnessConfig, ProviderConfig

    calls = []

    class SlowProvider:
        async def chat(self, messages, overrides=None):
            calls.append(1)
            await asyncio.sleep(1.5)
            return {"content": _json.dumps({"type": "final", "content": "ok"}),
                    "model": "slow", "latency_ms": 1500,
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1,
                              "total_tokens": 2, "cached_tokens": 0}}

    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(
        workspace_root=str(ws), retry_backoff_s=0,
        providers=[ProviderConfig(id="t", role="executor",
                                  base_url="https://mock.test/v1",
                                  model_name="m", api_key="test-key")])
    app = create_app(cfg, provider_factory=lambda pcfg: SlowProvider(),
                     data_dir=str(tmp_path / "data"))
    results = {}

    def post(name):
        with TestClient(app, raise_server_exceptions=False) as c:
            r = c.post("/api/runs", json={
                "goal": "say ok", "learn": False,
                "client_request_id": "dup-1"})
            results[name] = r.status_code

    threads = [threading.Thread(target=post, args=(n,)) for n in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(results.values()) == [200, 409], results
    assert len(calls) == 1


def test_api_body_size_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))
    from fastapi.testclient import TestClient

    from learning_harness.api.app import create_app
    from learning_harness.core.config import HarnessConfig

    ws = tmp_path / "ws"
    ws.mkdir()
    cfg = HarnessConfig(workspace_root=str(ws))
    app = create_app(cfg, data_dir=str(tmp_path / "data"))
    client = TestClient(app, raise_server_exceptions=False)
    huge = {"base_url": "https://x.example", "model_name": "m",
            "api_key": "A" * (3 * 1024 * 1024)}
    resp = client.post("/api/settings", json=huge)
    assert resp.status_code == 413
    # 正常大小写请求不受影响
    ok = client.post("/api/settings", json={
        "base_url": "https://x.example", "model_name": "m"})
    assert ok.status_code == 200
    assert client.get("/api/health").status_code == 200
    assert os.path.exists(str(tmp_path / "data"))

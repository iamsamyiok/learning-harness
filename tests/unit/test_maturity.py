# -*- coding: utf-8 -*-
"""成熟度冲刺回归: i18n / 哈希 embedding / core 常驻 / 自动课程 /
数据可靠性 / 安全边界 / SDK 稳定性 / 示例可运行。"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from learning_harness.api.app import create_app
from learning_harness.core.i18n import normalize_lang, resolve_lang, t
from learning_harness.learning.curriculum import generate_curriculum
from learning_harness.main import main
from learning_harness.memory.embedding import embedding_scores, hash_embed
from learning_harness.persistence.backup import BackupManager
from learning_harness.persistence.database import Database
from learning_harness.persistence.export import DataExporter, redact
from learning_harness.sdk import LearningHarness, LearningHarnessError
from conftest import join_threads

ROOT = Path(__file__).resolve().parents[2]
CAND = {"type": "rule", "title": "写文件前确认目录",
        "content": "写入前用 workspace.list_files 确认目录",
        "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]},
        "evidence_refs": ["step_1"], "evidence_level": "E1"}


def test_i18n_core_messages_and_fallback(monkeypatch):
    assert normalize_lang("en-US") == "en" and normalize_lang("fr") == "zh"
    assert t("memory_empty", "en") == "Memory is empty."
    assert t("memory_empty", "xx") == "记忆库为空。"
    monkeypatch.setenv("LEARNING_HARNESS_LANG", "en")
    assert resolve_lang() == "en" and resolve_lang("zh") == "zh"


def test_hash_embedding_deterministic_and_similar():
    assert hash_embed("write file") == hash_embed("write file")
    scores = embedding_scores("write a file in the directory",
                              ["write file into directory after listing",
                               "cook pasta with tomato"])
    assert scores[0] > scores[1] >= 0.0


def test_core_memory_always_injected_trial_never_core(tmp_path):
    with LearningHarness(data_dir=str(tmp_path / "d"), namespace="n1") as lh:
        lh.memory.upsert_item(
            "mem_core", "rule", "active", "core rule",
            {"namespace": "n1", "core": True}, 1,
            {"content": "always verify acceptance", "evidence_level": "E3"}, [])
        lh.memory.upsert_item(
            "mem_trial_core", "rule", "monitored", "trial core",
            {"namespace": "n1", "core": True}, 1,
            {"content": "trial must not be resident", "evidence_level": "E1"}, [])
        out = lh.search("completely unrelated cooking question")
        ids = [i["id"] for i in out["injected"]]
        assert "mem_core" in ids and "mem_trial_core" not in ids
        assert next(i for i in out["injected"] if i["id"] == "mem_core")["core"]
    with LearningHarness(data_dir=str(tmp_path / "d"), namespace="other") as lh:
        assert lh.search("anything")["injected"] == []  # 命名空间隔离含 core


def test_curriculum_from_failure_signals():
    out = generate_curriculum(
        proposals=[{"status": "rejected",
                    "payload": {"title": "edit duplicate trap",
                                "content": "replace failed on duplicate"},
                    "validation": {"contract": {"reason_codes": ["X"]}}}],
        memories=[{"regression_count": 2, "title": "log count",
                   "content": {"content": "count ERROR in log"}}])
    assert out["tasks"] and all(t["acceptance"] for t in out["tasks"])
    assert generate_curriculum()["tasks"]  # 无信号给入门课程
    assert generate_curriculum() == generate_curriculum()  # 确定性


def test_old_database_upgrades_and_future_schema_rejected(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, applied_at TEXT)")
    conn.execute("INSERT INTO schema_migrations VALUES(1, '2026-01-01')")
    conn.execute("CREATE TABLE memory_items(id TEXT PRIMARY KEY, item_type TEXT, "
                 "status TEXT, scope_json TEXT, current_version_id TEXT, title TEXT, "
                 "usage_count INTEGER, verified_outcomes INTEGER, "
                 "regression_count INTEGER, created_at TEXT)")
    conn.commit(); conn.close()
    db = Database(str(path))  # 旧库自动补迁移与新列
    cols = {r[1] for r in db.query("PRAGMA table_info(memory_items)")}
    assert {"expires_at", "support_runs_json"} <= cols and db.integrity_ok()
    db.execute("INSERT INTO schema_migrations VALUES(9999, '2999-01-01')")
    db.close()
    with pytest.raises(RuntimeError, match="高于本程序支持"):
        Database(str(path))
    # 迁移失败必须关连接, 否则 Windows 下文件被锁住无法移动/删除
    moved = tmp_path / "old-moved.db"
    path.rename(moved)
    moved.rename(path)


def test_concurrent_writers_and_backup_restore_roundtrip(tmp_path):
    db = Database(str(tmp_path / "harness.db"))
    errors = []
    barrier = threading.Barrier(4)

    def write(n):
        try:
            barrier.wait(timeout=30)
            for i in range(30):
                db.execute("INSERT INTO tasks(id, goal, created_at) VALUES(?,?,?)",
                           (f"t{n}-{i}", "g", "2026-01-01"))
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    try:
        [th.start() for th in threads]
        join_threads(threads, description="并发写库线程")
        assert not errors and len(db.query("SELECT id FROM tasks")) == 120
        # 备份目录含空格与 #: verify_backup 的 SQLite URI 必须正确编码(Windows 路径)
        mgr = BackupManager(db, str(tmp_path / "back ups #1"))
        info = mgr.backup()
        db.execute("DELETE FROM tasks")
        assert db.query("SELECT id FROM tasks") == []
        out = mgr.restore(info["path"])
        assert len(db.query("SELECT id FROM tasks")) == 120
        assert Path(out["previous_db_saved_as"]).exists()
        # 损坏备份被拒绝且原库不动
        bad = tmp_path / "bad.db"
        bad.write_bytes(b"not sqlite")
        with pytest.raises(Exception):
            mgr.restore(str(bad))
        assert len(db.query("SELECT id FROM tasks")) == 120
    finally:
        db.close()   # 断言失败也关连接, 否则 Windows tmp 清理锁文件


def test_export_redaction_covers_tokens_pii_and_nested_json(tmp_path):
    secret = "ghp_" + "A" * 24
    payload = {"note": f"token {secret} mail a@example.com phone 13800138000",
               "nested": json.dumps({"api_key": "sk-" + "b" * 20,
                                     "text": "Bearer " + "c" * 24})}
    text = json.dumps(redact(payload))
    for leaked in (secret, "a@example.com", "13800138000", "sk-" + "b" * 20):
        assert leaked not in text
    db = Database(str(tmp_path / "harness.db"))
    try:
        db.execute("INSERT INTO tasks(id, goal, created_at) VALUES('t1',?,?)",
                   (f"goal with {secret}", "2026-01-01"))
        out = DataExporter(db).export_all(output_dir=str(tmp_path / "exp"))
        exported = Path(out["files"]["tasks"]).read_text(encoding="utf-8")
        assert secret not in exported
    finally:
        db.close()


def test_api_workspace_confinement_headers_health_curriculum(cfg, tmp_path):
    app = create_app(cfg, data_dir=cfg.data_dir)
    with TestClient(app) as c:
        r = c.get("/api/health")
        assert r.status_code == 200 and "admission_rate" in r.json()
        assert r.headers["x-content-type-options"] == "nosniff"
        assert c.get("/api/curriculum").json()["tasks"]
        escape = c.post("/api/runs", json={"goal": "hi",
                                           "workspace": str(tmp_path.parent)})
        assert escape.status_code == 400
        assert c.post("/api/runs", json={"goal": "  "}).status_code == 400


def test_sdk_validation_context_manager_and_curriculum(tmp_path):
    with pytest.raises(LearningHarnessError):
        LearningHarness(data_dir=str(tmp_path), embedding_mode="nope")
    with LearningHarness(data_dir=str(tmp_path / "s")) as lh:
        assert lh.api_version == "1"
        with pytest.raises(LearningHarnessError):
            lh.learn_candidate({}, passed=True, valid_refs={"step_1"})
        lh.learn_candidate(dict(CAND), passed=True, valid_refs={"step_1"},
                           task_type="file_task")
        assert lh.curriculum()["tasks"]


def test_cli_lang_json_and_curriculum(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))
    main(["memory", "--lang", "en", "--json", "--workspace", str(tmp_path)])
    assert json.loads(capsys.readouterr().out) == []
    out_file = tmp_path / "curriculum.json"
    main(["curriculum", "--out", str(out_file), "--workspace", str(tmp_path)])
    assert json.loads(out_file.read_text(encoding="utf-8"))["tasks"]


def test_examples_are_runnable():
    # 模拟 Windows 英文版控制台(cp1252): 示例打印中文 JSON 不能崩溃,
    # 输出按 UTF-8 解码(CI 抓到的真实失败)。
    import os
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}
    for name in ("sdk_quickstart.py", "contract_demo.py", "benchmark_demo.py"):
        r = subprocess.run([sys.executable, str(ROOT / "examples" / name)],
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=180, cwd=ROOT, env=env)  # Windows 冷启动+杀毒扫描, 60s 偶发不够
        assert r.returncode == 0, (name, r.stdout, r.stderr)

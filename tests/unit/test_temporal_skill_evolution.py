# -*- coding: utf-8 -*-
"""吸收批次 A+B: 时序图谱 + 技能库进化(借思想不借代码)。

A: valid_from/valid_until、冲突 supersede 带时间线、检索按有效性过滤、
   旧 DB 迁移、API/UI 可见。
B: 技能版本化、演示/教训分层、弱技能修复候选、留出验证才保留、
   艾宾浩斯强度仅确定性通过才增强。
合同准入不绕过、脱敏、证据边界一并断言。
"""
from __future__ import annotations

import datetime
import sqlite3

from learning_harness.governance import contract as C
from learning_harness.learning.skill_evolution import (
    classify_layer, held_out_gate, initial_strength, repair_candidate,
    retention, update_strength, weak_reasons)
from learning_harness.memory.temporal import validity_state
from learning_harness.persistence.database import Database
from learning_harness.sdk import LearningHarness

NOW = datetime.datetime.now(datetime.timezone.utc)
TOOLS = ["workspace.write_file", "workspace.read_file"]


def _lh(tmp_path):
    return LearningHarness(data_dir=str(tmp_path / "data"),
                           registered_tools=TOOLS)


def _convention(lh, title="金额负数用括号", content="金额负数用括号表示并保留两位小数",
                **extra):
    cand = {"type": "convention", "title": title, "content": content,
            "scope": {"keywords": ["金额", "负数"]},
            "evidence_refs": ["step_1"], "evidence_level": "E1", **extra}
    out, = lh.learn_candidate(cand, passed=True, valid_refs={"step_1"},
                              goal="金额负数格式")
    return out


def _skill(lh, title="写文件技能"):
    out, = lh.learn_skill_from_trajectory(
        title=title, goal="创建文件并检查内容",
        tool_calls=[{"tool_name": "workspace.write_file", "status": "succeeded"},
                    {"tool_name": "workspace.read_file", "status": "succeeded"}],
        passed=True, valid_refs={"step_1"}, evidence_refs=["step_1"],
        task_type="file_task")
    assert out["status"] == "monitored"
    return out["memory_item_id"]


# ── A 时序图谱 ──
def test_validity_state_windows():
    assert validity_state({"valid_from": "2020-01-01T00:00:00+00:00"})["state"] == "current"
    future = (NOW + datetime.timedelta(days=1)).isoformat()
    assert validity_state({"valid_from": future})["reason"] == "not_yet_valid"
    past = (NOW - datetime.timedelta(days=1)).isoformat()
    assert validity_state({"valid_until": past})["reason"] == "validity_expired"
    assert validity_state({"valid_from": future, "valid_until": past})["state"] == "invalid"
    assert validity_state({"valid_until": "not-a-date"})["injectable"] is False


def test_contract_rejects_invalid_and_past_window(tmp_path):
    lh = _lh(tmp_path)
    out = _convention(lh, valid_from="2027-01-01T00:00:00+00:00",
                      valid_until="2026-01-01T00:00:00+00:00")
    assert out["status"] == "rejected"
    assert out["reason_codes"] == [C.INVALID_VALIDITY_WINDOW]
    out = _convention(lh, title="已失效的价格规则",
                      valid_until=(NOW - datetime.timedelta(days=1)).isoformat())
    assert out["status"] == "rejected"
    assert lh.memory.list_items() == []
    lh.close()


def test_future_memory_not_injected_until_valid(tmp_path):
    lh = _lh(tmp_path)
    future = (NOW + datetime.timedelta(days=7)).isoformat()
    out = _convention(lh, valid_from=future)
    assert out["status"] == "monitored"
    item = lh.memory.get(out["memory_item_id"])
    assert item["valid_from"] == future
    hits = lh.search("金额负数格式怎么处理")
    assert hits["injected"] == []
    assert {"id": item["id"], "reason": "not_yet_valid"} in hits["skipped"]
    lh.close()


def test_expired_validity_not_injected(tmp_path):
    lh = _lh(tmp_path)
    out = _convention(lh)
    mid = out["memory_item_id"]
    lh.memory.set_validity(
        mid, valid_from=(NOW - datetime.timedelta(days=2)).isoformat(),
        valid_until=(NOW - datetime.timedelta(hours=1)).isoformat())
    hits = lh.search("金额负数格式怎么处理")
    assert all(i["id"] != mid for i in hits["injected"])
    assert {"id": mid, "reason": "validity_expired"} in hits["skipped"]
    lh.close()


def test_conflict_supersede_closes_validity_with_timeline(tmp_path):
    lh = _lh(tmp_path)
    old = _convention(lh, title="enable local caching",
                      content="always enable local caching for amounts")
    # 同主题反极性约束 → 冲突, 合同 supersede 旧者(同 test_auto_supersede 形态)
    cand = {"type": "constraint", "title": "disable local caching",
            "content": "never enable local caching for amounts",
            "scope": {"keywords": ["金额", "缓存"]},
            "evidence_refs": ["step_1"], "evidence_level": "E1"}
    out, = lh.learn_candidate(cand, passed=True, valid_refs={"step_1"},
                              goal="金额缓存")
    assert out["status"] == "monitored"
    old_item = lh.memory.get(old["memory_item_id"])
    new_item = lh.memory.get(out["memory_item_id"])
    assert old_item["status"] == "superseded"
    assert old_item["valid_until"]  # 失效时间收口
    assert old_item["superseded_by"] == new_item["id"]
    assert old_item["id"] in new_item["supersedes"]
    timeline = lh.memory_timeline(old_item["id"])
    kinds = [e["kind"] for e in timeline["events"]]
    assert "superseded_by" in kinds and "valid_until" in kinds
    assert timeline["validity"]["state"] == "expired"
    lh.close()


def test_old_db_migration_backfills_valid_from(tmp_path):
    # 模拟旧库: 只有旧列的 memory_items + 一条旧记忆
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE memory_items (id TEXT PRIMARY KEY, "
                 "item_type TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', "
                 "scope_json TEXT DEFAULT '{}', current_version_id TEXT, "
                 "title TEXT, usage_count INTEGER DEFAULT 0, "
                 "verified_outcomes INTEGER DEFAULT 0, "
                 "regression_count INTEGER DEFAULT 0, created_at TEXT NOT NULL)")
    conn.execute("INSERT INTO memory_items(id, item_type, status, title, "
                 "created_at) VALUES('mem_old', 'convention', 'active', "
                 "'旧惯例', '2026-01-01T00:00:00+00:00')")
    conn.commit(); conn.close()
    db = Database(path)
    cols = {r[1] for r in db.query("PRAGMA table_info(memory_items)")}
    assert {"valid_from", "valid_until", "superseded_by", "supersedes_json",
            "strength_json"} <= cols
    row = db.query("SELECT valid_from FROM memory_items WHERE id='mem_old'")[0]
    assert row[0] == "2026-01-01T00:00:00+00:00"
    assert db.query("SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name='skill_records'")
    assert db.integrity_ok()
    db.close()
    # 再次打开幂等
    db = Database(path); db.close()


def test_retire_and_restore_validity(tmp_path):
    lh = _lh(tmp_path)
    mid = _convention(lh)["memory_item_id"]
    lh.forget(mid, "暂时不用")
    item = lh.memory.get(mid)
    assert item["status"] == "invalidated" and item["valid_until"]
    lh.restore(mid)
    item = lh.memory.get(mid)
    assert item["status"] == "monitored" and item["valid_until"] is None
    lh.close()


def test_api_timeline_and_skills(tmp_path, cfg):
    from fastapi.testclient import TestClient
    from learning_harness.api.app import create_app
    app = create_app(cfg, data_dir=str(tmp_path / "data"))
    with TestClient(app) as client:
        assert client.get("/api/memory/nope/timeline").status_code == 404
        skills = client.get("/api/skills")
        assert skills.status_code == 200
        assert "evolution" in skills.json()
        assert client.get("/api/skills/nope/evolution").status_code == 404


# ── B 技能进化 ──
def test_skill_version_layer_and_demonstration(tmp_path):
    lh = _lh(tmp_path)
    sid = _skill(lh)
    skill, = lh.skills()
    assert skill["version"] == 1 and skill["parent_id"] == ""
    assert skill["layer"] == "task_specific"  # 绑了 task_type
    assert skill["demonstrations"] == 1 and skill["lessons"] == 0
    assert skill["strength"]["verified_passes"] == 1
    assert skill["retention"] > 0.9
    report = lh.skill_evolution()
    assert report["skills"][0]["demonstrations_by_layer"]["task_specific"] == 1
    assert lh.memory.get(sid)["valid_from"]
    lh.close()


def test_classify_layer_general_vs_specific():
    assert classify_layer({"tools": ["workspace.write_file"]},
                          "先读后写的通用做法") == "general"
    assert classify_layer({"task_types": ["file_task"]}, "x") == "task_specific"
    assert classify_layer({}, "修改 report.md 的格式") == "task_specific"


def test_strength_only_grows_on_verified_pass():
    base = initial_strength(now=NOW, verified=True)
    # 未验证 / 注入来源不增强
    assert update_strength(base, None, source="acceptance", now=NOW) == base
    assert update_strength(base, True, source="injection", now=NOW) == base
    # 确定性通过增强, 且间隔越久涨得越多
    soon = update_strength(base, True, source="test",
                           now=NOW + datetime.timedelta(days=1))
    later = update_strength(base, True, source="acceptance",
                            now=NOW + datetime.timedelta(days=30))
    assert soon["stability_days"] > base["stability_days"]
    assert later["stability_days"] > soon["stability_days"]
    # 确定性失败只缩短
    failed = update_strength(base, False, source="acceptance", now=NOW)
    assert failed["stability_days"] < base["stability_days"]
    # 衰减: 时间越久保留率越低
    assert retention(base, NOW + datetime.timedelta(days=30)) < \
        retention(base, NOW + datetime.timedelta(days=1))


def test_outcome_records_demonstration_lesson_and_strength(tmp_path):
    lh = _lh(tmp_path)
    sid = _skill(lh)
    before = lh.memory.get(sid)["strength"]["stability_days"]
    # 未验证不记录不增强
    assert lh.governance.lifecycle_after_outcome([sid], None, "r0") == []
    assert lh.memory.get(sid)["strength"]["stability_days"] == before
    assert len(lh.memory.skill_records(sid)) == 1  # 只有初始演示
    # 确定性通过: 演示 + 强度增强
    lh.memory.record_outcome(sid, True)
    lh.governance.lifecycle_after_outcome([sid], True, "r1")
    assert lh.memory.get(sid)["strength"]["stability_days"] > before
    # 确定性失败: 教训
    lh.memory.record_outcome(sid, False)
    lh.governance.lifecycle_after_outcome([sid], False, "r2")
    kinds = [r["kind"] for r in lh.memory.skill_records(sid)]
    assert kinds.count("demonstration") == 2 and kinds.count("lesson") == 1
    lh.close()


def test_weak_skill_detection_and_repair_candidate(tmp_path):
    lh = _lh(tmp_path)
    sid = _skill(lh)
    for i in range(3):
        lh.memory.record_outcome(sid, False)
        actions = lh.governance.lifecycle_after_outcome([sid], False, f"r{i}")
    item = lh.memory.get(sid)
    assert weak_reasons(item)
    assert any(a["action"] == "skill_weak_detected" for a in actions)
    lessons = [r["payload"] for r in lh.memory.skill_records(sid, kind="lesson")]
    cand = repair_candidate(item, lessons, evidence_refs=["held_out:r1"])
    assert cand["skill_version"] == 2
    assert cand["skill_parent_id"] == sid
    assert cand["held_out_required"] is True
    assert "修复要点" in cand["content"]
    lh.close()


def test_held_out_gate_rules():
    item = {"verified_outcomes": 1, "regression_count": 3}
    assert held_out_gate(item, [{"passed": True}] * 2)["kept"] is False
    assert held_out_gate(item, [{"passed": True}, {"passed": True},
                                {"passed": None}])["kept"] is False
    assert held_out_gate(item, [{"passed": True}, {"passed": False},
                                {"passed": False}])["kept"] is False
    assert held_out_gate(item, [{"passed": True}] * 3)["kept"] is True
    # 父版成功率高时新版不能更差
    strong = {"verified_outcomes": 9, "regression_count": 1}
    assert held_out_gate(strong, [{"passed": True}, {"passed": True},
                                  {"passed": True}, {"passed": False},
                                  {"passed": True}])["kept"] is False


def _seed_held_out(lh, results, prefix="held"):
    """在本库 evaluations 表种留出运行的确定性验收结论。"""
    import json
    ids = []
    for i, passed in enumerate(results):
        rid = f"{prefix}_{i}_{passed}"
        lh.db.execute(
            "INSERT INTO evaluations(id, run_id, evaluator_type, criteria_json, "
            "result_json, confidence_note) VALUES(?,?,?,?,?,?)",
            (f"eval_{rid}", rid, "deterministic", "{}",
             json.dumps({"passed": passed}), ""))
        ids.append(rid)
    return ids


def test_repair_skill_kept_only_after_held_out_pass(tmp_path):
    lh = _lh(tmp_path)
    sid = _skill(lh)
    for i in range(3):
        lh.memory.record_outcome(sid, False)
        lh.governance.lifecycle_after_outcome([sid], False, f"r{i}")
    # 留出失败: 不保留, 父版不变
    bad = _seed_held_out(lh, [True, False, False])
    out = lh.repair_skill(sid, bad)
    assert out["kept"] is False
    # 父版已被合同回滚(回归超标), 修复流程不改变它, 直到新版保留才 supersede
    assert lh.memory.get(sid)["status"] == "rolled_back"
    assert len(lh.skills()) == 1
    # 自报/不存在的运行: 不可判, 不保留
    out = lh.repair_skill(sid, ["nope1", "nope2", "nope3"])
    assert out["kept"] is False and len(lh.skills()) == 1
    # 留出通过 + 合同准入: 新版保留, 父版 supersede 带时间线
    good = _seed_held_out(lh, [True, True, True], prefix="heldok")
    out = lh.repair_skill(sid, good)
    assert out["kept"] is True, out
    parent = lh.memory.get(sid)
    child = lh.memory.get(out["memory_item_id"])
    assert parent["status"] == "superseded"
    assert parent["superseded_by"] == child["id"] and parent["valid_until"]
    child_skill = [s for s in lh.skills() if s["id"] == child["id"]][0]
    assert child_skill["version"] == 2 and child_skill["parent_id"] == sid
    assert child_skill["lessons"] >= 1
    lh.close()


def test_repair_candidate_parent_must_exist(tmp_path):
    lh = _lh(tmp_path)
    cand = {"type": "skill", "title": "修复版技能", "content": "按步骤写文件",
            "scope": {"tools": ["workspace.write_file"]},
            "steps": [{"tool": "workspace.write_file"}],
            "evidence_refs": ["step_1"], "skill_version": 2,
            "skill_parent_id": "mem_missing"}
    out, = lh.learn_candidate(cand, passed=True, valid_refs={"step_1"})
    assert out["status"] == "validation_failed"
    lh.close()


def test_skill_records_redacted(tmp_path):
    lh = _lh(tmp_path)
    sid = _skill(lh)
    lh.memory.add_skill_record(sid, {
        "kind": "lesson", "layer": "general",
        "detail": "失败时用了 sk-1234567890abcdefghij 和 test@example.com"})
    rec = lh.memory.skill_records(sid, kind="lesson")[-1]
    assert "sk-1234567890" not in str(rec["payload"])
    assert "test@example.com" not in str(rec["payload"])
    lh.close()

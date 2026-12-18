# -*- coding: utf-8 -*-
"""M3: 记忆分型(事实/惯例/流程/错误教训/偏好)+ 错误学习弱注入转正。"""
from __future__ import annotations

import datetime

from learning_harness.application.run_service import Harness
from learning_harness.governance import contract as C
from learning_harness.learning.proposals import ProposalService
from learning_harness.memory.retriever import Retriever
from learning_harness.memory.typing import (
    canonical_type, decay_factor, is_weak, policy_for, type_summary)

PASS = {"passed": True, "outcome": "verified_success", "task_type": "file_task"}
FAIL = {"passed": False, "outcome": "unverified", "task_type": "file_task"}


def reflection(**prop):
    base = {"type": "convention", "title": "金额写入保留两位小数",
            "content": "金额字段写入文件时保留两位小数, 不要截断",
            "scope": {"task_types": ["file_task"], "keywords": ["金额", "money"]},
            "evidence_refs": ["step_2"], "counterexamples": [],
            "evidence_level": "E1"}
    return {"summary": "s", "learning_value": "medium", "observations": [],
            "hypotheses": [], "proposals": [{**base, **prop}]}


def service(h):
    return ProposalService(h.proposals, h.memory,
                           valid_refs={"step_2", "run", "result"},
                           registered_tools=["workspace.write_file"],
                           governance=h.governance)


def test_legacy_type_mapping_compatible():
    assert canonical_type("rule") == "convention"
    assert canonical_type("constraint") == "convention"
    assert canonical_type("heuristic") == "convention"
    assert canonical_type("failure_pattern") == "error_lesson"
    assert canonical_type("skill") == "procedure"
    assert canonical_type("fact") == "fact"
    assert canonical_type("preference") == "preference"
    assert canonical_type("unknown") == "convention"
    # 旧记忆无 memory_type 时按 item_type 推导, 无需迁移
    old = {"item_type": "failure_pattern", "status": "monitored", "content": {}}
    assert canonical_type(item=old) == "error_lesson" and is_weak(old)


def test_type_policies_differ():
    assert policy_for("error_lesson")["weak_injection"] is True
    assert policy_for("error_lesson")["allow_failed_run"] is True
    assert policy_for("fact")["decay_half_life_days"] > \
        policy_for("error_lesson")["decay_half_life_days"]
    assert policy_for("convention")["injection_priority"] > \
        policy_for("error_lesson")["injection_priority"]
    now = datetime.datetime.now(datetime.timezone.utc)
    old = (now - datetime.timedelta(days=180)).isoformat()
    fact = {"item_type": "fact", "created_at": old, "content": {}}
    lesson = {"item_type": "error_lesson", "created_at": old, "content": {}}
    assert decay_factor(fact, now) > decay_factor(lesson, now)


def test_error_lesson_from_failed_run_weak_injection(cfg):
    h = Harness(cfg)
    out, = service(h).submit(
        reflection(type="error_lesson", title="金额截断导致验收失败",
                   content="金额不要截断小数; " + "详细背景说明。" * 60),
        "run_1", context=FAIL)
    assert out["status"] == "monitored"
    assert out["decision"]["memory_type"] == "error_lesson"
    assert out["decision"]["weak_injection"] is True
    item = h.memory.get(out["memory_item_id"])
    assert item["content"]["memory_type"] == "error_lesson"
    assert item["content"]["weak_injection"] is True
    assert item["content"]["trial_max_injections"] == 8     # 类型独立试用参数
    assert item["content"]["promote_verified"] == 2
    block, detail = Retriever.format_item(item, max_chars=3000)
    assert detail == "weak_summary" and len(block) <= 280   # 弱注入摘要上限
    assert "避坑·未验证" in block and "错误教训" in block
    h.close()


def test_fact_and_preference_admission_rules(cfg):
    h = Harness(cfg)
    out, = service(h).submit(reflection(type="fact", title="配置文件是 JSON"),
                             "run_1", context=FAIL)
    assert out["status"] == "rejected"
    assert out["reason_codes"] == [C.ACCEPTANCE_FAILED]
    # 偏好可由用户确认准入(无确定性验收)
    out, = service(h).submit(
        reflection(type="preference", title="用户偏好中文回复",
                   content="回复用户时使用中文"),
        "run_2", context={"passed": None, "outcome": "user_confirmed",
                          "task_type": "file_task"})
    assert out["status"] == "monitored"
    item = h.memory.get(out["memory_item_id"])
    assert item["content"]["memory_type"] == "preference"
    assert item["content"]["weak_injection"] is False
    h.close()


def test_error_lesson_promotes_and_clears_weak(cfg):
    h = Harness(cfg)
    out, = service(h).submit(
        reflection(type="error_lesson", title="日期格式写错导致失败",
                   content="日期写入文件用 YYYY-MM-DD 格式"),
        "run_1", context=FAIL)
    item_id = out["memory_item_id"]
    # 两次已验证成功(门槛 2, 低于全局 3)后转正
    for i in range(2):
        h.memory.record_outcome(item_id, True)
    actions = h.governance.lifecycle_after_outcome([item_id], True, "run_2")
    assert actions and actions[0]["action"] == "promoted"
    assert actions[0]["reason_code"] == C.ERROR_LESSON_PROMOTED
    item = h.memory.get(item_id)
    assert item["status"] == "active"
    assert item["content"]["weak_injection"] is False
    assert item["content"]["evidence_level"] == "E2"
    assert not is_weak(item)
    h.close()


def test_retrieval_type_priority_and_summary(cfg):
    h = Harness(cfg)
    svc = service(h)
    conv, = svc.submit(reflection(), "run_1", context=PASS)
    lesson, = svc.submit(
        reflection(type="error_lesson", title="金额小数截断的教训",
                   content="金额保留两位小数, 截断会失败"),
        "run_2", context=FAIL)
    items = [h.memory.get(conv["memory_item_id"]),
             h.memory.get(lesson["memory_item_id"])]
    for it in items:
        it["relevance"] = 0.8
    ranked = Retriever(h.memory).rank(items, "把金额写入文件", task_type="file_task")
    assert ranked[0]["id"] == conv["memory_item_id"]       # 惯例优先于弱教训
    assert ranked[0]["score_parts"]["type_priority"] > \
        ranked[1]["score_parts"]["type_priority"]
    assert ranked[1]["score_parts"]["weak_injection"] is True
    summary = type_summary(h.memory.list_items())
    assert summary["convention"]["total"] == 1
    assert summary["error_lesson"]["weak"] == 1
    from learning_harness.memory.advanced import health_metrics
    health = health_metrics(h.proposals.list(), h.memory.list_items(), [])
    assert health["memories_by_type"]["error_lesson"]["total"] == 1
    h.close()


def test_procedure_without_steps_and_skill_still_checked(cfg):
    h = Harness(cfg)
    out, = service(h).submit(
        reflection(type="procedure", title="发布前检查流程",
                   content="发布前依次跑测试、查文档、构建产物"),
        "run_1", context=PASS)
    assert out["status"] == "monitored"
    assert h.memory.get(out["memory_item_id"])["content"]["memory_type"] \
        == "procedure"
    out, = service(h).submit(
        reflection(type="skill", title="空技能", content="没有步骤的技能"),
        "run_2", context=PASS)
    assert out["status"] == "validation_failed"
    h.close()

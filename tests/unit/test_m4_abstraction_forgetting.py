# -*- coding: utf-8 -*-
"""M4: 合并抽象(supports/conflicts/supersedes)+ 主动遗忘失效可审计可恢复。"""
from __future__ import annotations

import datetime

import pytest

from learning_harness.application.run_service import Harness
from learning_harness.core import errors
from learning_harness.governance import contract as C
from learning_harness.learning.abstraction import abstract_candidates
from learning_harness.learning.proposals import ProposalService
from learning_harness.memory.retriever import Retriever
from learning_harness.sdk import LearningHarness

PASS = {"passed": True, "outcome": "verified_success", "task_type": "file_task"}


def seed(h, title, content, keywords):
    svc = ProposalService(h.proposals, h.memory, valid_refs={"step_2"},
                          registered_tools=[], governance=h.governance)
    out, = svc.submit(
        {"observations": [], "proposals": [{
            "type": "convention", "title": title, "content": content,
            "scope": {"task_types": ["file_task"], "keywords": keywords},
            "evidence_refs": ["step_2"], "counterexamples": []}]},
        "run_seed", context=PASS)
    assert out["status"] == "monitored", out
    return out["memory_item_id"]


def seed_money(h):
    a = seed(h, "金额保留两位小数", "金额 money 写入文件保留两位小数 decimal",
             ["金额", "money"])
    b = seed(h, "金额不要截断", "金额 money 小数 decimal 不要截断 truncate",
             ["金额", "money"])
    return a, b


def test_cluster_and_synthesize(cfg):
    h = Harness(cfg)
    a, b = seed_money(h)
    groups = abstract_candidates(h.memory.list_items())
    assert len(groups) == 1
    cand = groups[0]["candidate"]
    assert set(groups[0]["member_ids"]) == {a, b}
    assert cand["type"] == "convention"
    assert set(cand["evidence_refs"]) == {a, b}
    assert all(r["relation"] == "supports" for r in groups[0]["relations"])
    groups = abstract_candidates(h.memory.list_items(), supersede=True)
    assert all(r["relation"] == "supersedes" for r in groups[0]["relations"])
    h.close()


def test_abstract_via_sdk_admitted_by_contract(tmp_path):
    with LearningHarness(data_dir=str(tmp_path / "d")) as lh:
        for title, content in [("金额保留两位小数", "金额 money 保留两位小数 decimal"),
                               ("金额不要截断", "金额 money 小数 decimal 不要截断")]:
            out = lh.learn_candidate(
                {"type": "convention", "title": title, "content": content,
                 "scope": {"task_types": ["file_task"],
                           "keywords": ["金额", "money"]},
                 "evidence_refs": ["step_1"], "counterexamples": []},
                passed=True, valid_refs={"step_1"}, task_type="file_task")
            assert out[0]["status"] == "monitored"
        results = lh.abstract()
        assert len(results) == 1 and results[0]["status"] == "monitored"
        titles = [m["title"] for m in lh.memory.list_items()]
        assert any(t.startswith("通用规则") for t in titles)


def test_forget_and_restore_audited(cfg):
    h = Harness(cfg)
    a, _ = seed_money(h)
    out = h.governance.forget_memory(a, "惯例已变更", actor="user")
    assert out["status"] == "invalidated"
    assert h.memory.get(a)["status"] == "invalidated"
    # 失效后不再注入
    res = Retriever(h.memory).retrieve("把金额 money 写入文件",
                                       task_type="file_task")
    assert a not in [i["id"] for i in res["injected"]]
    audit = h.approvals.all_for(a)
    assert any(x["decision"] == "invalidated"
               and x["scope"]["reason_code"] == C.MEMORY_INVALIDATED
               for x in audit)
    with pytest.raises(errors.HarnessError):
        h.governance.forget_memory(a, "重复失效")
    out = h.governance.restore_memory(a)
    assert out["status"] == "monitored"          # 恢复到失效前状态
    assert h.memory.get(a)["status"] == "monitored"
    audit = h.approvals.all_for(a)
    assert any(x["decision"] == "restored" for x in audit)
    h.close()


def test_sweep_stale_only_unverified_decayed(cfg):
    h = Harness(cfg)
    a, b = seed_money(h)
    old = (datetime.datetime.now(datetime.timezone.utc)
           - datetime.timedelta(days=2000)).isoformat()
    for item_id in (a, b):
        h.memory.set_status(item_id, "active")
        h.memory.db.execute(
            "UPDATE memory_items SET created_at=? WHERE id=?", (old, item_id))
    h.memory.record_outcome(b, True)             # 有验证成功 → 不自动失效
    actions = h.governance.sweep_stale()
    assert [x["memory_item_id"] for x in actions] == [a]
    assert h.memory.get(a)["status"] == "invalidated"
    assert h.memory.get(b)["status"] == "active"
    # 可恢复
    assert h.governance.restore_memory(a)["status"] == "active"
    h.close()


def test_supersede_inherits_credit_not_conflict(cfg):
    """同惯例换措辞 supersede 继承已验证计数; 冲突取代不继承。"""
    h = Harness(cfg)
    # 真实样本(r26): 两条同惯例 sim 0.281 走 supersedes 档
    a = seed(h, "会议纪要标题格式惯例",
             "在工作区创建会议纪要时，文件第一行必须是标题，且统一以【重要】开头（例如：【重要】1月会议纪要）。原因: 用户明确规定了项目惯例。边界: 仅适用于会议纪要类型的文件",
             ["会议纪要", "标题"])
    h.memory.record_outcome(a, True)
    h.memory.record_outcome(a, True)
    h.memory.add_support(a, "run_x")
    # 换措辞同惯例: sim 在 supersedes 档
    svc = ProposalService(h.proposals, h.memory, valid_refs={"step_2"},
                          registered_tools=[], governance=h.governance)
    out, = svc.submit(
        {"observations": [], "proposals": [{
            "type": "convention", "title": "会议纪要与文档创建惯例",
            "content": "当用户要求按照项目惯例创建会议纪要或文档时，第一行需包含特定标题（如【重要】等），正文按要求记录讨论内容。原因: 满足用户对项目特定格式和惯例的要求。边界: 仅适用于明确要求按惯例创建会议纪要或特定文档的任务",
            "scope": {"task_types": ["file_task"], "keywords": ["会议纪要", "文档"]},
            "evidence_refs": ["step_2"], "counterexamples": []}]},
        "run_y", context=PASS)
    assert out["status"] == "monitored" and out.get("superseded"), out
    new = h.memory.get(out["memory_item_id"])
    assert new["verified_outcomes"] >= 2, new
    assert "run_x" in new["support_runs"]
    h.close()

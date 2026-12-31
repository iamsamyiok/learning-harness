# -*- coding: utf-8 -*-
"""学错真实退出(2026-12-31 实测发现并修复):
1) 教一次合同条款必须落库, 否则信用分配无从核对;
2) needs_acceptance 的记忆不靠通用成功晋升;
3) 回归 2 次自动回滚(实测轮次口径)。"""
from learning_harness.sdk import LearningHarness


def _teach(tmp_path, text, keywords):
    lh = LearningHarness(data_dir=str(tmp_path / "data"))
    r = lh.teach_convention(text, scope_keywords=keywords)
    mid = r["results"][0]["memory_item_id"]
    return lh, mid


def test_contract_clauses_persisted(tmp_path):
    lh, mid = _teach(tmp_path, "购物清单惯例：每行前面加【重要】标记。",
                     ["购物清单"])
    item = lh.memory.get(mid)
    clauses = item["content"]["contract_clauses"]
    assert clauses["acceptance"][0]["text"] == "【重要】"
    assert clauses["exit"]["rollback_regressions"] == 2


def test_needs_acceptance_never_promotes_on_generic_success(tmp_path):
    lh, mid = _teach(tmp_path, "报表金额一律写成 0.00。", ["报表", "金额"])
    assert lh.memory.get(mid)["content"]["contract_clauses"][
        "needs_acceptance"] is True
    for _ in range(4):
        lh.memory.record_outcome(mid, True)
        lh.governance.lifecycle_after_outcome([mid], True)
    assert lh.memory.get(mid)["status"] == "monitored"


def test_two_regressions_roll_back(tmp_path):
    lh, mid = _teach(tmp_path, "报表金额保留一位小数不用千分位。",
                     ["报表", "金额"])
    lh.memory.record_outcome(mid, False)
    assert lh.governance.lifecycle_after_outcome([mid], False) == []
    lh.memory.record_outcome(mid, False)
    actions = lh.governance.lifecycle_after_outcome([mid], False)
    assert actions[0]["action"] == "rolled_back"
    assert lh.memory.get(mid)["status"] == "rolled_back"

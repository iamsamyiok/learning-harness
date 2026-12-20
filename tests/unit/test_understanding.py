# -*- coding: utf-8 -*-
"""理解层五部分: 因果/自考/重构/预测验证/主动求知。"""
from learning_harness.learning.understanding import (
    attribute_failure, causal_structure, concept_restructure,
    enrich_candidate, exploration_tasks, grade_self_exam,
    prediction_verdict, self_exam_tasks, uncertainty_score,
    understand_report)

RULE = {"content": "负金额用括号表示，如 (¥1,200.00)",
        "reason": "财务报表防篡改且负数醒目",
        "boundary": "仅适用于报表金额，不适用于数量与温度"}


def test_causal_structure_full_and_missing():
    cs = causal_structure(RULE)
    assert cs["completeness"] == 1.0 and cs["missing"] == []
    assert "防篡改" in cs["reason"] and "数量" in cs["boundary"]
    bare = causal_structure("负金额用括号表示")
    assert bare["missing"] == ["reason", "boundary"]
    assert bare["completeness"] == 0.0
    parsed = causal_structure("负金额用括号，因为防篡改。仅适用于报表金额。")
    assert parsed["missing"] == [] and "防篡改" in parsed["reason"]


def test_enrich_candidate_marks_missing_not_invent():
    out = enrich_candidate(dict(RULE))
    assert "原因:" in out["content"] and "边界:" in out["content"]
    assert out["causal"]["missing"] == []
    bare = enrich_candidate({"content": "负金额用括号"})
    assert bare["causal"]["missing"] == ["reason", "boundary"]
    assert "原因:" not in bare["content"]


def test_attribute_failure_layers():
    assert attribute_failure(RULE, "该情况不适用此规则")["layer"] == "boundary"
    assert attribute_failure(RULE, "原因不成立，前提变了")["layer"] == "reason"
    assert attribute_failure(RULE, "格式写错了")["layer"] == "rule"
    assert attribute_failure("负金额用括号", "失败了")["layer"] == "reason"


def test_self_exam_tasks_and_grading():
    tasks = self_exam_tasks(RULE)
    kinds = {t["kind"] for t in tasks}
    assert {"boundary_in", "boundary_out"} <= kinds
    ok = grade_self_exam([{"kind": "boundary_in", "passed": True},
                          {"kind": "boundary_out", "passed": True},
                          {"kind": "counterfactual", "passed": True},
                          {"kind": "cross_domain", "passed": False}])
    assert ok["verdict"] == "promote" and ok["reason_code"] == "SELF_EXAM_PASSED"
    bad = grade_self_exam([{"kind": "boundary_out", "passed": False},
                           {"kind": "boundary_in", "passed": True}])
    assert bad["verdict"] == "stay_trial" and bad["fix_layers"] == ["boundary"]
    assert grade_self_exam([])["verdict"] == "stay_trial"  # fail closed
    probe = self_exam_tasks("负金额用括号表示")
    assert any(t["kind"] == "boundary_probe" for t in probe)


def test_concept_restructure_blocked_and_allowed():
    existing = [{"id": "m1", "title": "负金额括号",
                 "content": {"content": "负金额用括号表示"}}]
    new = {"title": "负金额负号", "content": "负金额改用负号表示",
           "reason": "新报表规范", "boundary": "仅适用于内部报表"}
    blocked = concept_restructure(new, existing, ["把余额写入 balance.txt"])
    assert blocked["action"] == "blocked"
    allowed = concept_restructure(
        new, existing, ["内部报表余额曾用括号"])
    assert allowed["action"] == "restructure"
    assert concept_restructure({"content": "日期用 DD-Mon-YYYY"},
                               existing)["action"] == "no_conflict"


def test_prediction_verdict_honest():
    win = prediction_verdict({"none": [False] * 8, "rule": [True] * 4 + [False] * 4,
                              "model": [True] * 7 + [False]})
    assert win["model_wins"] and "初步成立" in win["verdict"]
    lose = prediction_verdict({"none": [False] * 8, "rule": [True] * 8,
                               "model": [True] * 8})
    assert not lose["model_wins"] and "未成立" in lose["verdict"]
    few = prediction_verdict({"none": [False], "rule": [True], "model": [True]})
    assert not few["enough_samples"] and "样本不足" in few["verdict"]


def test_uncertainty_and_exploration_ranking():
    shaky = {"id": "m1", "content": {"content": "负金额用括号",
                                     "evidence_level": "E1"}}
    solid = {"id": "m2", "content": {
        "content": "负金额用括号\n原因: 防篡改\n边界: 仅报表金额",
        "evidence_level": "E3"}}
    u1 = uncertainty_score(shaky, {"passed": 1, "failed": 3})
    u2 = uncertainty_score(solid, {"passed": 9, "failed": 1})
    assert u1["score"] > u2["score"]
    tasks = exploration_tasks([solid, shaky],
                              {"m1": {"passed": 1, "failed": 3},
                               "m2": {"passed": 9, "failed": 1}})
    assert tasks[0]["uncertainty"]["memory_id"] == "m1"
    assert tasks[0]["kind"] == "fill_causal"


def test_understand_report_and_schema_fields():
    rep = understand_report(RULE["content"], [])
    assert rep["causal"]["missing"] == ["reason", "boundary"]
    assert rep["self_exam_tasks"] and "不证明真理解" in rep["note"]
    from learning_harness.core.schema import ProposalCandidate
    p = ProposalCandidate(type="convention", title="t", content="c",
                          reason="r", boundary="b")
    assert p.reason == "r" and p.boundary == "b"

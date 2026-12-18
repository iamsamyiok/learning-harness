# -*- coding: utf-8 -*-
"""M5: 自动课程失败分布 + 合同自调参受限/审计/可回滚 + 蒸馏/信用。"""
from __future__ import annotations

from learning_harness.governance.tuning import BOUNDS, clamp_params, propose_tuning
from learning_harness.learning.curriculum import failure_distribution, generate_curriculum
from learning_harness.learning.distill import credit_report, distill_skill, tool_credit
from learning_harness.sdk import LearningHarness

CUR = {"contract_trial_max_injections": 5, "contract_trial_ttl_days": 30,
       "contract_promote_verified": 3, "contract_rollback_regressions": 2}


def test_failure_distribution_and_weighted_curriculum():
    proposals = [{"status": "rejected",
                  "payload": {"type": "error_lesson", "title": "json 格式错误"},
                  "validation": {"contract": {"reason_codes": ["CONTRACT_ACCEPTANCE_FAILED"]}}}] * 3
    memories = [{"status": "active", "item_type": "rule", "regression_count": 2,
                 "title": "编辑文件", "content": {"content": "edit replace"}}]
    runs = [{"status": "failed", "goal": "创建 json 文件"}]
    dist = failure_distribution(proposals, memories, runs)
    assert dist["by_reason_code"]["CONTRACT_ACCEPTANCE_FAILED"] == 3
    assert dist["by_memory_type"]["error_lesson"] == 3
    assert dist["failed_runs"] == 1 and dist["regressed_memories"] == 1
    out = generate_curriculum(proposals, memories, runs, max_tasks=4)
    assert out["failure_distribution"]["total_failure_signals"] > 0
    assert out["tasks"] and all("repeats" in t["curriculum"]
                                and "difficulty" in t["curriculum"]
                                for t in out["tasks"])
    top = out["tasks"][0]["curriculum"]
    assert top["weight"] >= out["tasks"][-1]["curriculum"]["weight"]


def test_tuning_bounded_and_sample_gated():
    small = propose_tuning({"proposals_total": 3}, CUR)
    assert small["changes"] == {}
    health = {"proposals_total": 50, "promotions": 0, "rollbacks": 4,
              "admission_rate": 0.1, "injection_verified_rate": 0.2,
              "reason_code_distribution": {"CONTRACT_TRIAL_EXHAUSTED": 6}}
    out = propose_tuning(health, CUR)
    assert out["proposed"]["contract_trial_max_injections"] == 6
    assert out["proposed"]["contract_promote_verified"] == 4
    assert out["proposed"]["contract_rollback_regressions"] == 1
    assert out["proposed"]["contract_trial_ttl_days"] == 37
    # 边界钳制: 已在上限不再越界
    at_max = {k: hi for k, (lo, hi) in BOUNDS.items()}
    out = propose_tuning(health, at_max)
    assert all(out["proposed"][k] <= BOUNDS[k][1] for k in BOUNDS)
    assert clamp_params({"contract_promote_verified": 99}) == {
        "contract_promote_verified": 5}


def test_distill_and_credit(tmp_path):
    calls = [{"tool": "workspace.read_file", "status": "succeeded"},
             {"tool": "workspace.write_file", "status": "succeeded"},
             {"tool": "workspace.write_file", "status": "failed"}]
    credit = tool_credit(calls)
    assert credit["workspace.write_file"]["credit"] == 0.5
    bad = distill_skill(title="t", goal="g", tool_calls=calls, passed=False,
                        valid_refs={"step_1"}, evidence_refs=["step_1"])
    assert bad["candidate"] is None
    with LearningHarness(data_dir=str(tmp_path / "d"),
                            registered_tools=["workspace.read_file",
                                              "workspace.write_file"]) as lh:
        out = lh.distill(title="写文件流程", goal="创建文件", tool_calls=calls,
                         passed=True, valid_refs={"step_1"},
                         evidence_refs=["step_1"], task_type="file_task")
        assert out["candidate"]["type"] == "procedure"
        assert out["disposition"][0]["status"] == "monitored"
        report = lh.credit_report()
        assert report["by_type"]["procedure"]["count"] == 1
        tune = lh.tune()
        assert tune["changes"] == {}        # 样本不足不调参
    rows = credit_report([{"id": "m1", "title": "x", "status": "active",
                           "item_type": "rule", "content": {},
                           "verified_outcomes": 5, "regression_count": 0,
                           "usage_count": 6, "support_runs": []}])
    assert rows["memories"][0]["utility"] > 0.8

# -*- coding: utf-8 -*-
"""无人值守五项 + Quick 第二包(架构重构/推理实验)回归。"""
import os

from learning_harness.evaluation import (quick_reasoning_experiment,
                                         quick_refactor_plan)
from learning_harness.harness.unattended import (
    acceptance_coverage, check_data_protection, check_reply_numbers,
    clamp_token_budget, repair_decision, snapshot_data_files)


def test_quick_refactor_plan_runs():
    assert quick_refactor_plan.main([]) == 0


def test_quick_reasoning_experiment_runs(capsys):
    assert quick_reasoning_experiment.main([]) == 0
    assert "合成演示数据" in capsys.readouterr().out


def test_data_protection_flags_modified_csv(tmp_path):
    (tmp_path / "expenses.csv").write_text("a,1\n", encoding="utf-8")
    before = snapshot_data_files(str(tmp_path))
    (tmp_path / "expenses.csv").write_text("a,999\n", encoding="utf-8")
    after = snapshot_data_files(str(tmp_path))
    v = check_data_protection(before, after, "分析 expenses.csv 出报表")
    assert v == [{"file": "expenses.csv", "kind": "modified"}]
    # 目标明确要求修改则放行
    assert check_data_protection(
        before, after, "修改 expenses.csv 更新金额") == []


def test_data_protection_flags_deleted(tmp_path):
    (tmp_path / "data.json").write_text("{}", encoding="utf-8")
    before = snapshot_data_files(str(tmp_path))
    os.remove(tmp_path / "data.json")
    v = check_data_protection(before, snapshot_data_files(str(tmp_path)))
    assert v[0]["kind"] == "deleted"


def test_reply_numbers_mismatch():
    assert check_reply_numbers(
        "总计 99,999.99 元", ["总计 14,271.38"]) == ["99,999.99"]
    assert check_reply_numbers(
        "总计 14,271.38 元", ["总计 14271.38"]) == []
    assert check_reply_numbers("完成", ["x"]) == []


def test_token_hard_ceiling():
    assert clamp_token_budget(0) == 400_000
    assert clamp_token_budget(10_000_000) == 400_000
    assert clamp_token_budget(80_000) == 80_000


def test_acceptance_coverage_and_repair_cap():
    assert acceptance_coverage({})["covered"] is False
    assert acceptance_coverage({"file_exists": "a"})["covered"] is True
    assert repair_decision(0)["action"] == "retry"
    d = repair_decision(2)
    assert d["action"] == "exhausted" and d["flag"] == "REPAIR_EXHAUSTED"

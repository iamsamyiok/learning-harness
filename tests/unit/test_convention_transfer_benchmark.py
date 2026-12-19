# -*- coding: utf-8 -*-
"""惯例迁移 benchmark 任务集的离线校验(未调用任何模型)。

前两轮真实模型配对实验无记忆组 58/60, 天花板, 测不出记忆的作用。
这套任务测的是: 种子阶段学到的、模型事先不可能知道的项目惯例,
能否迁移到没见过的新值上。这里只校验验收本身有区分度 ——
按惯例写的 gold 输出全过, 常规默认写法(无记忆时的自然猜测)全不过。
这不证明模型会这样答, 更不证明学习有效; 运行协议见
docs/convention-transfer-benchmark.md(预注册, 尚未运行)。
"""
from __future__ import annotations

import json
from pathlib import Path

from learning_harness.evaluation.acceptance import AcceptanceCriteria
from learning_harness.evaluation.benchmark import BenchmarkDataset

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "benchmarks"


def _passed_count(tasks, files, workspace: Path) -> int:
    for name, text in files.items():
        (workspace / name).write_text(text, encoding="utf-8", newline="\n")
    return sum(
        AcceptanceCriteria(t["acceptance"]).evaluate({}, str(workspace))["passed"]
        for t in tasks
    )


def test_convention_task_sets_load_and_pair_up():
    seed = BenchmarkDataset(str(BENCH / "benchmark_tasks_convention_seed.json"))
    transfer = BenchmarkDataset(str(BENCH / "benchmark_tasks_convention_transfer.json"))
    assert len(seed) == 12 and len(transfer) == 12
    # 种子明说惯例, 迁移只说「按项目惯例」不复述惯例本身 —— 否则无记忆组也能照抄
    assert all("项目惯例" in t["goal"] for t in seed.tasks)
    assert all("按项目惯例" in t["goal"] for t in transfer.tasks)


def test_convention_acceptance_discriminates_gold_from_naive_defaults(tmp_path):
    transfer = BenchmarkDataset(str(BENCH / "benchmark_tasks_convention_transfer.json"))
    data = json.loads((BENCH / "convention_gold_and_naive.json").read_text(encoding="utf-8"))
    gold_dir = tmp_path / "gold"
    naive_dir = tmp_path / "naive"
    gold_dir.mkdir()
    naive_dir.mkdir()
    assert _passed_count(transfer.tasks, data["gold"], gold_dir) == 12
    assert _passed_count(transfer.tasks, data["naive_default"], naive_dir) == 0


# ── 更难变体(组合/干扰/冲突, 24 个迁移任务): 同样只做离线区分度校验,
# 预注册协议见 docs/convention-transfer-benchmark.md, 尚未对真实模型运行 ──

def test_hard_convention_variant_categories_and_counts():
    seed = BenchmarkDataset(str(BENCH / "benchmark_tasks_convention_hard_seed.json"))
    transfer = BenchmarkDataset(
        str(BENCH / "benchmark_tasks_convention_hard_transfer.json"))
    assert len(seed) == 16 and len(transfer) == 24
    for prefix in ("combo_", "distractor_", "conflict_"):
        assert sum(t["task_id"].startswith(prefix) for t in transfer.tasks) == 8
    assert all("项目惯例" in t["goal"] for t in seed.tasks)
    assert all("按项目惯例" in t["goal"] for t in transfer.tasks)
    # 迁移目标不复述惯例定义本身(干扰项里的外部格式与冲突项的例外声明除外,
    # 它们是题目的一部分); 否则无记忆组也能照抄定义
    for t in transfer.tasks:
        for definition in ("DD-Mon-YYYY", "HhMMm", "rel_主", "FAMILY, Given",
                           "向零截断", "千分比"):
            assert definition not in t["goal"], t["task_id"]


def test_hard_convention_acceptance_discriminates_gold_from_naive(tmp_path):
    seed = BenchmarkDataset(str(BENCH / "benchmark_tasks_convention_hard_seed.json"))
    transfer = BenchmarkDataset(
        str(BENCH / "benchmark_tasks_convention_hard_transfer.json"))
    data = json.loads(
        (BENCH / "convention_hard_gold_and_naive.json").read_text(encoding="utf-8"))
    dirs = {}
    for name in ("seed_gold", "gold", "naive_default"):
        dirs[name] = tmp_path / name
        dirs[name].mkdir()
    assert _passed_count(seed.tasks, data["seed_gold"], dirs["seed_gold"]) == 16
    assert _passed_count(transfer.tasks, data["gold"], dirs["gold"]) == 24
    # 常规默认/照抄干扰项/用错优先规则: 一个都不能过(近 0, 实测 0)
    assert _passed_count(
        transfer.tasks, data["naive_default"], dirs["naive_default"]) == 0

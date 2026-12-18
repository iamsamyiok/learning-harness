# -*- coding: utf-8 -*-
"""基准实验的执行策略: 服务侧错误不得混进"任务失败"。"""
from __future__ import annotations

import json
import pathlib

import pytest

from learning_harness.core import errors
from learning_harness.evaluation.benchmark import BenchmarkDataset
from learning_harness.evaluation.benchmark_runner import BenchmarkAborted, run_experiment


def _out(passed=True, code="", injected=0, latency=1000):
    return {"passed": passed, "latency_ms": latency, "memory_injected": ["m"] * injected,
            "error_code": code, "reply": ""}


class FakeHarness:
    """按调用顺序吐出预设结果(可按"有/无记忆"分别编排), 记录工作区。"""

    def __init__(self, script=None):
        self.script = script or (lambda use_memory, n: _out())
        self.calls: list[tuple] = []
        self.kwargs: list[dict] = []

    async def execute(self, goal, acceptance, task_type=None, use_memory=True, learn=True, workspace=None, **kw):
        self.calls.append((use_memory, workspace))
        self.kwargs.append(kw)
        item = self.script(use_memory, len(self.calls))
        if isinstance(item, Exception):
            raise item
        return item


def _dataset():
    return BenchmarkDataset([{"task_id": "t1", "task_type": "file_task", "goal": "g",
                              "acceptance": {"output_contains": {"text": "ok"}}}])


def _run(harness, runs=1, tmp_path=None, **kw):
    logs = []
    result = _dataset()
    import asyncio
    # 结果目录一律用临时目录: 空串会变成相对路径 results/, 把带本机路径的文件写进仓库根目录。
    base_dir = kw.pop("base_dir", None) or str(tmp_path or pathlib.mkdtemp(prefix="lh-bench-"))
    out = asyncio.run(run_experiment(harness, result, runs, base_dir, log=logs.append,
                                     sleep=_no_sleep, **kw))
    return out, logs


async def _no_sleep(_seconds):
    return None


def test_clean_experiment_is_valid_and_retries_nothing(tmp_path):
    h = FakeHarness(lambda mem, n: _out(injected=1 if mem else 0))
    result, _ = _run(h, base_dir=str(tmp_path))
    assert result["valid"] is True
    # 配对阶段必须冻结记忆状态(预注册协议), 且不学习
    assert all(k.get("freeze_memory") is True for k in h.kwargs)
    assert result["provider_errors"] == {"retried_then_ok": 0, "unresolved": 0}
    assert len(result["baseline_runs"]) == 1 and len(result["candidate_runs"]) == 1
    saved = json.load(open(result["path"], encoding="utf-8"))
    assert saved["valid"] is True and saved["report"]["verdict"]            # 有效性标记写回了结果文件


def test_transient_provider_error_is_retried_in_a_fresh_workspace(tmp_path):
    seen: dict = {}

    def script(mem, n):                                   # 无记忆组第 1 次被限速, 重跑后成功
        seen[mem] = seen.get(mem, 0) + 1
        if not mem and seen[mem] == 1:
            return _out(code="MODEL_RATE_LIMIT")
        return _out(passed=True, injected=1 if mem else 0)

    h = FakeHarness(script)
    result, logs = _run(h, base_dir=str(tmp_path))
    assert result["valid"] is True and result["provider_errors"]["retried_then_ok"] == 1
    assert result["baseline_runs"][0]["passed"] is True and result["baseline_runs"][0]["retried"] is True
    import os
    assert [os.path.basename(c[1]) for c in h.calls if not c[0]] == ["t1-base-0", "t1-base-0-retry1"]   # 重跑用新工作区
    assert any("重跑(1/3)" in line for line in logs)


def test_agent_failure_is_not_retried_and_stays_a_failure(tmp_path):
    h = FakeHarness(lambda mem, n: _out(passed=False, code="ACTION_PARSE_ERROR"))
    result, _ = _run(h, base_dir=str(tmp_path))
    assert result["valid"] is True                                          # 模型没按格式回答 = Agent 的失败, 不是服务故障
    assert result["baseline_runs"][0]["passed"] is False and len(h.calls) == 2


def test_retries_exhausted_marks_the_experiment_invalid(tmp_path):
    h = FakeHarness(lambda mem, n: _out(passed=False, code="MODEL_UNAVAILABLE"))
    result, _ = _run(h, base_dir=str(tmp_path), max_retries=2)
    assert result["valid"] is False and result["provider_errors"]["unresolved"] == 2
    assert len(h.calls) == 6                                                # 每次运行 1 + 2 次重跑, 共两组


def test_quota_exhaustion_aborts_and_keeps_partial_results(tmp_path):
    seq = iter([_out(passed=True), _out(code="MODEL_QUOTA_EXHAUSTED")])
    h = FakeHarness(lambda mem, n: next(seq))
    with pytest.raises(BenchmarkAborted, match="实验中止"):
        _run(h, base_dir=str(tmp_path))
    files = list((tmp_path / "results").glob("experiment-*-ABORTED.json"))
    assert len(files) == 1
    partial = json.load(open(files[0], encoding="utf-8"))
    assert partial["aborted"] is True and partial["valid"] is False
    assert len(partial["baseline_runs"]) == 1 and partial["candidate_runs"] == []   # 已跑完的没丢


def test_missing_key_before_any_run_aborts(tmp_path):
    h = FakeHarness(lambda mem, n: errors.MODEL_AUTH_ERROR("no key"))
    with pytest.raises(BenchmarkAborted, match="MODEL_AUTH_ERROR"):
        _run(h, base_dir=str(tmp_path))
    files = list((tmp_path / "results").glob("experiment-*.json"))
    assert len(files) == 1 and files[0].name.endswith("ABORTED.json")      # 没有留下任何"看起来有效"的结果


def test_gap_is_waited_between_runs(tmp_path):
    waited = []

    async def fake_sleep(seconds):
        waited.append(seconds)

    import asyncio
    h = FakeHarness()
    asyncio.run(run_experiment(h, _dataset(), 1, str(tmp_path), gap_s=2.5, log=lambda *_: None, sleep=fake_sleep))
    assert waited == [2.5, 2.5]


def test_benchmark_confirm_approves_only_workspace_tools():
    """基准一次性工作区: workspace 文件工具可覆盖种子文件, shell 闸门不放。"""
    from learning_harness.evaluation.benchmark_runner import _benchmark_confirm
    assert _benchmark_confirm("approval", "workspace.edit: 覆盖已有文件") is True
    assert _benchmark_confirm("approval", "workspace.write_file: 覆盖已有文件") is True
    assert _benchmark_confirm("approval", "shell.run: 最高风险") is False
    assert _benchmark_confirm("approval", "freehand.delegate_task: x") is False
    assert _benchmark_confirm("ask_user", "workspace.edit: ?") is False


def test_benchmark_confirm_and_record_fields(tmp_path):
    """记录须带 task_type 与 token 用量(纵向分组与成本报告依赖)。"""
    class H:
        async def execute(self, goal, acceptance, task_type=None, use_memory=True,
                          learn=True, workspace=None, **kw):
            return {"passed": True, "latency_ms": 5, "error_code": "",
                    "memory_injected": ["m"] if use_memory else [],
                    "usage_total": {"prompt_tokens": 100, "completion_tokens": 10},
                    "model_calls": 2, "tool_calls": 1, "turns": 2}
    result, _ = _run(H(), base_dir=str(tmp_path))
    rec = result["candidate_runs"][0]
    assert rec["task_type"] == "file_task"
    assert rec["prompt_tokens"] == 100 and rec["completion_tokens"] == 10
    assert result["report"]["candidate"]["avg_prompt_tokens"] == 100
    assert result["report"]["longitudinal"]["candidate"]["by_task_type"]["file_task"]["n"] == 1

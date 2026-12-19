# -*- coding: utf-8 -*-
"""失败转考题: 不可变 Run Bundle + 一键转用例 + 改进门禁。"""
import json

import pytest

from learning_harness.evaluation.benchmark import BenchmarkDataset
from learning_harness.evaluation.exam import ExamStore, RunBundle, failure_to_exam


def _bundle(status="failed", passed=False):
    return RunBundle.create(
        "run-1",
        {"goal": "把日期写成 DD-Mon-YYYY", "task_type": "file_task"},
        {"status": status, "end_reason": "acceptance_not_passed",
         "api_key": "sk-should-not-appear"},
        [{"seq": 1, "event_type": "run.started", "payload": {}}],
        [{"call_id": "c1", "tool_name": "workspace.write", "status": "done", "args": {}}],
        [{"criteria": {"file_contains": {"path": "out.txt", "text": "05-Jan-2026"}},
          "result": {"passed": passed,
                     "checks": [{"name": "file_contains:out.txt", "passed": passed}]}}])


def test_bundle_immutable_and_tamper_evident():
    b = _bundle()
    assert b.verify() and b.failed
    assert "sk-should-not-appear" not in json.dumps(b.to_dict())
    d = b.to_dict()
    d["task"]["goal"] = "改过的目标"
    with pytest.raises(ValueError):
        RunBundle.from_dict(d)
    with pytest.raises(Exception):
        b.run_id = "run-2"  # frozen


def test_failure_to_exam_is_benchmark_task():
    exam = failure_to_exam(_bundle())
    assert exam["task_id"].startswith("exam-")
    assert exam["failure"]["failed_checks"] == ["file_contains:out.txt"]
    assert len(BenchmarkDataset([exam])) == 1
    # 同一失败重复转, 同一道考题
    assert failure_to_exam(_bundle())["task_id"] == exam["task_id"]


def test_success_run_cannot_become_exam():
    with pytest.raises(ValueError):
        failure_to_exam(_bundle(status="succeeded", passed=True))


def test_store_write_once_and_gate(tmp_path):
    store = ExamStore(tmp_path / "exams")
    exam = store.add_failure(_bundle())
    assert store.add_failure(_bundle())["task_id"] == exam["task_id"]  # 幂等
    assert store.load_bundle(exam["source_bundle_hash"]).verify()
    assert store.gate({})["passed"] is False          # 缺考不放行
    assert store.gate({exam["task_id"]: False})["passed"] is False
    verdict = store.gate({exam["task_id"]: True})
    assert verdict == {"passed": True, "total": 1, "missing": [], "failed": []}

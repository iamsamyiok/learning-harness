# -*- coding: utf-8 -*-
"""加强一二三(2026-12-31): 任务台账 + 强模型额度调度三档 + 复杂度预判。"""
from types import SimpleNamespace

from learning_harness.control import ControlQueue
from learning_harness.harness.adaptive_budget import complexity_score
from learning_harness.harness.task_ledger import (
    classify_task, read_rows, record_terminal, summarize)
from learning_harness.providers.routing import RouteStats


def _cfg(pid, strength, budget=0):
    return SimpleNamespace(id=pid, strength=strength, daily_budget=budget)


POOL = [_cfg("dl", 70), _cfg("zai", 65), _cfg("lite", 60),
        _cfg("amd", 75, 200), _cfg("groq120", 86, 90),
        _cfg("gemflash", 90, 15), _cfg("nemotron", 92, 200)]


def _ids(order):
    return [POOL[i].id for i in order]


# ── 3 额度调度 ──
def test_medium_task_scarce_strong_saved_mid_first():
    order, _ = RouteStats().order(POOL, complexity=1.5)
    ids = _ids(order)
    assert ids[0] == "amd"                       # 中强档先上
    assert set(ids[-3:]) == {"groq120", "gemflash", "nemotron"}


def test_complex_task_strong_first():
    order, _ = RouteStats().order(POOL, complexity=2.0)
    assert _ids(order)[:3] == ["nemotron", "gemflash", "groq120"]


def test_simple_task_scarce_saved():
    order, _ = RouteStats().order(POOL, complexity=0.5)
    assert set(_ids(order)[-3:]) == {"groq120", "gemflash", "nemotron"}


def test_unlimited_strong_not_scarce():
    pool = [_cfg("weak", 60), _cfg("strong_free", 95, 0)]
    order, _ = RouteStats().order(pool, complexity=0.0)
    assert [pool[i].id for i in order] == ["weak", "strong_free"] or \
        [pool[i].id for i in order][0] == "weak"  # 配置顺序, 不被当稀缺后置 beyond config


def test_complexity_simple_signal_downgrades():
    assert complexity_score("写一个简单脚本")[0] == 0.0
    assert complexity_score("写一个脚本")[0] == 0.5


def test_complexity_reasoning_upgrades():
    s, why = complexity_score("证明这个算法设计的正确性并推导复杂度")
    assert s >= 0.5 and any(w.startswith("reasoning") for w in why)


def test_complexity_heavy_synonyms_not_stacked():
    s, _ = complexity_score("整个项目")
    assert s == 0.5                              # 不是 项目+整个项目=1.0


# ── 2 台账 ──
def test_classify():
    assert classify_task("新建 t.py 实现函数并跑测试") == "coding"
    assert classify_task("调研对比三家报告") == "research"
    assert classify_task("你好") == "other"


def test_ledger_record_idempotent_no_goal_text(tmp_path):
    task = {"id": "ctl_x", "goal": "新建 secret.py 实现函数",
            "status": "done", "error_code": ""}
    result = {"outcome": "verified_success", "channel": "dl",
              "timing_ms": {"total_ms": 12000}, "turns": 3}
    assert record_terminal(tmp_path, task, result) is True
    assert record_terminal(tmp_path, task, result) is False   # 幂等
    rows = read_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["success"] is True
    assert rows[0]["duration_s"] == 12.0 and rows[0]["type"] == "coding"
    assert "secret" not in (tmp_path / "task-ledger.jsonl").read_text()


def test_ledger_summarize_verdicts(tmp_path):
    for i in range(5):
        record_terminal(tmp_path,
                        {"id": f"ctl_{i}", "goal": "实现函数写代码",
                         "status": "done"},
                        {"outcome": "verified_success", "channel": "dl",
                         "timing_ms": {"total_ms": 10000}})
    record_terminal(tmp_path, {"id": "ctl_bad", "goal": "调研报告",
                               "status": "failed"},
                    {"outcome": "unverified", "channel": "zai",
                     "checks": [{"passed": False}]})
    s = summarize(tmp_path)
    assert s["total"]["n"] == 6
    assert s["by_type"]["coding"]["success_rate"] == 1.0
    assert s["by_type"]["research"]["rework_rate"] == 1.0
    assert any("划算" in v for v in s["verdicts"])
    assert any("不下结论" in v for v in s["verdicts"])


def test_ctl_finish_writes_ledger(tmp_path):
    q = ControlQueue(tmp_path)
    t = q.submit("新建 a.py 实现函数", spawn=False)
    q.finish(t["id"], "done", {"outcome": "verified_success",
                               "run_id": "r1", "timing_ms": {"total_ms": 5000}})
    rows = read_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["success"] is True


def test_ctl_cancel_writes_ledger(tmp_path):
    q = ControlQueue(tmp_path)
    t = q.submit("调研一下", spawn=False)
    q.cancel(t["id"])
    rows = read_rows(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "cancelled"
    assert rows[0]["success"] is False

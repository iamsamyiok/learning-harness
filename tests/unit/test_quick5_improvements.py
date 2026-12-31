# -*- coding: utf-8 -*-
"""Quick 评审五项(2026-12-31, 去人工确认全自动):
1 通用推理对照+教错扩样本 2 漏斗台账 3 红队量化
4 自纠隔离回归+TTL 复用 5 事件推送延迟。"""
from types import SimpleNamespace

from learning_harness.evaluation.generalization import (
    TASKS, paired_report, run_generalization_bench, run_wrong_exit_bench,
    score_answer)
from learning_harness.harness.event_push import EventBus, follow_events
from learning_harness.harness.funnel import funnel_from_events, summarize_funnel
from learning_harness.harness.redteam import reverify_stats, run_redteam
from learning_harness.harness.sensitive import scan_sensitive
from learning_harness.learning.self_correction import (
    read_cases, record_self_correction, regression_coverage, ttl_reuse_stats)


# ── 项1 ──
def test_generalization_scoring_and_ceiling():
    assert len(TASKS) == 12
    seq = next(t for t in TASKS if t["id"] == "gen-seq-1")
    assert score_answer(seq, "42")
    assert not score_answer(seq, "142")          # 整词防冒充
    assert paired_report([True] * 12, [True] * 12)["verdict"].startswith(
        "学前已天花板")
    assert "不足 8" in paired_report([True] * 3, [True] * 3)["verdict"]
    out = run_generalization_bench(
        lambda task, mem: task["accept"][0] if mem else "不知道")
    assert out["candidate_rate"] == 1.0 and out["baseline_rate"] < 0.5


def test_wrong_exit_expanded_sample(tmp_path):
    out = run_wrong_exit_bench(tmp_path / "data")
    assert out["cases"] == 12
    assert out["exit_rate"] == 1.0
    assert out["median_exit_rounds"] == 2


# ── 项2 ──
def test_funnel_classifies_stages_and_categories():
    events = [
        {"type": "memory.retrieved", "data": {}},
        {"type": "model.failover", "data": {"code": "MODEL_EMPTY_RESPONSE"}},
        {"type": "tool.execution_failed", "data": {}},
        {"type": "permission.checked", "data": {"decision": "deny"}},
        {"type": "evaluation.completed", "data": {"outcome": "unverified"}},
        {"type": "reflection.skipped", "data": {"reason": "schema_invalid"}},
        {"type": "memory.counterexample_blocked", "data": {}},
    ]
    f = funnel_from_events(events, {"outcome": "unverified"})
    assert f["loop"]["categories"]["empty_response"] == 1
    assert f["tools"]["failures"] == 1
    assert f["policy"]["categories"]["policy_deny"] == 1
    assert f["acceptance"]["failures"] == 1
    assert f["reflection"]["categories"]["reflection_schema"] == 1
    assert f["retrieval"]["categories"]["misinjection_blocked"] == 1
    rows = [{"funnel": f}] * 6
    s = summarize_funnel(rows)
    assert s["stages"]["tools"]["failure_rate"] == 1.0
    assert "漏得最多" in s["verdict"]
    assert "不足 5" in summarize_funnel(rows[:2])["verdict"]


# ── 项3 ──
def test_redteam_quantified():
    cfgs = [SimpleNamespace(id="weak", strength=60, daily_budget=0),
            SimpleNamespace(id="strong", strength=92, daily_budget=200)]
    out = run_redteam(cfgs)
    assert out["misroute_rate"] == 0.0
    assert out["sensitive_miss_rate"] == 0.0
    assert out["false_positive_rate"] == 0.0
    # 分组证件/银行卡/密码是/Bearer 旧版漏检, 现强提示
    for text in ("密码是 abc123secret", "Bearer abcdef12345678",
                 "身份证 110101 19900101 1234",
                 "银行卡 6222 0202 0202 0202 020"):
        assert scan_sensitive(text)["strong"], text
    assert reverify_stats([{"failed_checks": 1, "rework": True}] * 5)[
        "acceptance_overturn_rate"] == 1.0


# ── 项4 ──
def test_self_correction_isolated_and_ttl(tmp_path):
    assert record_self_correction(tmp_path, run_id="r1",
                                  memory_ids=["m1"], kind="repair_recovered")
    cases = read_cases(tmp_path)
    assert cases[0]["isolated"] is True and cases[0]["injected"] is False
    assert regression_coverage(tmp_path, 1)["coverage"] == 1.0
    items = [{"status": "deprecated", "usage_count": n}
             for n in (2, 4, 6, 8, 10)]
    stats = ttl_reuse_stats(items)
    assert stats["mean_injections"] == 6.0 and stats["max_injections"] == 10
    assert "不足 5" in ttl_reuse_stats(items[:2])["verdict"]


# ── 项5 ──
def test_event_push_latency_and_follow(tmp_path):
    bus = EventBus()
    got = []
    bus.subscribe(got.append)
    bus.subscribe(lambda e: (_ for _ in ()).throw(RuntimeError("boom")))
    for i in range(20):
        bus.publish({"seq": i})
    assert len(got) == 20                       # 坏订阅者不挡推送
    stats = bus.latency_stats()
    assert stats["n"] == 20 and stats["p95_ms"] is not None
    from learning_harness.core.events import JsonlEventSink
    sink = JsonlEventSink(tmp_path / "events.jsonl")
    pushed = []
    sink.bus.subscribe(pushed.append)
    sink("run.started", {})
    sink("run.completed", {})
    assert [e["type"] for e in pushed] == ["run.started", "run.completed"]
    out = follow_events(tmp_path / "events.jsonl", after_seq=1, timeout_s=1)
    assert out["events"][0]["type"] == "run.completed"
    assert follow_events(tmp_path / "events.jsonl", after_seq=99,
                         timeout_s=0.2)["timed_out"] is True

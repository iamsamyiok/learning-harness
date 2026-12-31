# -*- coding: utf-8 -*-
"""Quick124 融入桥: 路由评分/合同 schema/压缩保真(2026-12-31)。"""
from types import SimpleNamespace

from learning_harness.governance.contract import evaluate_candidate
from learning_harness.harness.agent124_bridge import (
    channel_scores, summarize_preserving_facts, validate_candidate_schema)
from learning_harness.providers.routing import RouteStats


def _cfg(pid, strength=70, budget=0):
    return SimpleNamespace(id=pid, strength=strength, daily_budget=budget)


def test_channel_scores_cold_equal_and_degraded_lower():
    cfgs = [_cfg("a"), _cfg("b")]
    cold = channel_scores(cfgs, [{"id": "a", "attempts": 0,
                                  "success_rate": None},
                                 {"id": "b", "attempts": 0,
                                  "success_rate": None}])
    assert cold["a"] == cold["b"]
    warm = channel_scores(cfgs, [{"id": "a", "attempts": 10,
                                  "success_rate": 0.3},
                                 {"id": "b", "attempts": 10,
                                  "success_rate": 0.9}])
    assert warm["b"] > warm["a"]


def test_routing_same_tier_low_success_last():
    pool = [_cfg("flaky"), _cfg("solid")]
    rs = RouteStats()
    for _ in range(4):
        rs.record("flaky", False)   # 成功率 0, 未熔断前先成功清零
        rs.record("flaky", True)
    for _ in range(8):
        rs.record("solid", True)
    order, _ = rs.order(pool, complexity=0.0)
    assert [pool[i].id for i in order][0] == "solid"


def test_candidate_schema_type_gate():
    assert validate_candidate_schema({"title": "x", "scope": {}}) == []
    assert validate_candidate_schema({"scope": "bad"}) == ["scope:type"]
    verdict = evaluate_candidate(
        {"title": "x", "content": "y", "scope": "bad"},
        context={"passed": True})
    assert verdict["action"] == "reject"
    assert "CONTRACT_SCHEMA_INVALID" in verdict["reason_codes"]


def test_summarize_preserving_facts_keeps_numbers():
    text = ("Filler sentence here. Revenue was 14271.38 in region "
            "NORTH2024. More filler follows. " * 10)
    out = summarize_preserving_facts(text)
    assert "14271.38" in out and "NORTH2024" in out
    assert len(out) < len(text)

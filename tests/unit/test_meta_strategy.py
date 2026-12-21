# -*- coding: utf-8 -*-
"""ALMA 元策略融合(0.16.0): 候选生成/对照判定/回滚/档案/限幅。"""
import json
import random

from learning_harness.core.config import HarnessConfig
from learning_harness.learning.meta_strategy import (
    DEFAULT_STRATEGY, META_ADOPTED, META_INSUFFICIENT, META_REJECTED,
    META_ROLLBACK, MetaArchive, clamp_strategy, collect_signals, decide,
    paired_retrieval_eval, parse_model_suggestion, propose_candidate,
    run_meta_cycle, step_limited, strategy_from_config)


def _mem(mid, title, content, **kw):
    item = {"id": mid, "title": title, "status": "active",
            "content": {"content": content, "evidence_level": "E2",
                        "memory_type": kw.pop("memory_type", "convention")},
            "scope": kw.pop("scope", {}),
            "verified_outcomes": kw.pop("verified_outcomes", 0),
            "regression_count": kw.pop("regression_count", 0),
            "usage_count": 0, "support_runs": [], "created_at": "2026-12-01"}
    item.update(kw)
    return item


def test_clamp_and_step_limit():
    s = clamp_strategy({"min_relevance": 9, "top_k": 99, "evil": 1,
                        "budget_chars": "x"})
    assert s["min_relevance"] == 0.65 and s["top_k"] == 8
    assert "evil" not in s and s["budget_chars"] == 3000
    stepped = step_limited(DEFAULT_STRATEGY,
                           {"min_relevance": 0.30, "top_k": 8,
                            "type_priority_scale": 2.0})
    assert stepped["min_relevance"] == 0.40   # 单步至多 -0.05
    assert stepped["top_k"] == 6              # 单步至多 +1
    assert stepped["type_priority_scale"] == 1.25


def test_insufficient_sample_no_candidate():
    cand = propose_candidate(DEFAULT_STRATEGY, {"sample": 2})
    assert cand["changes"] == {}
    assert cand["reason_code"] == META_INSUFFICIENT


def test_not_injected_dominant_lowers_threshold():
    signals = collect_signals(
        {}, {"low_relevance": 10, "scope_mismatch": 2},
        [_mem("m1", "惯例", "负数金额用括号", verified_outcomes=3)])
    cand = propose_candidate(DEFAULT_STRATEGY, signals)
    assert cand["params"]["min_relevance"] == 0.40
    assert cand["params"]["top_k"] == 6
    assert cand["changes"]


def test_not_followed_dominant_raises_type_weight():
    mems = [_mem(f"m{i}", "惯例", "负数金额用括号", regression_count=3)
            for i in range(3)]
    signals = collect_signals({}, {}, mems)
    assert signals["injected_not_followed"] == 9
    cand = propose_candidate(DEFAULT_STRATEGY, signals)
    assert cand["params"]["type_priority_scale"] == 1.25
    assert cand["params"]["top_k"] == 4


def test_model_suggestion_sanitized_and_structural_recorded_only():
    sug = parse_model_suggestion(
        '建议如下 {"params": {"min_relevance": 0.1, "shell": "rm -rf"},'
        ' "structural": ["加图数据库"], "rationale": "试试"}')
    assert sug["params"] == {"min_relevance": 0.1}
    signals = {"sample": 20, "not_injected": 10, "injected_not_followed": 0,
               "partial": 0, "skipped_reasons": {"low_relevance": 10}}
    cand = propose_candidate(DEFAULT_STRATEGY, signals, model_suggestion=sug)
    assert cand["params"]["min_relevance"] >= 0.40  # 限幅, 不被模型带飞
    assert cand["structural_suggestions"] == ["加图数据库"]
    assert parse_model_suggestion("没有 json") is None


def _items_and_tasks():
    items = [
        _mem("money", "负数金额括号惯例", "报表里负数金额写成括号形式如 (980.5)",
             scope={"keywords": ["金额", "报表"]}),
        _mem("date", "日期格式惯例", "报表日期写成 DD-Mon-YYYY 如 03-Feb-2027",
             scope={"keywords": ["日期", "报表"]}),
        _mem("bool", "布尔 Y N 惯例", "布尔值写 Y 或 N 不写 true false",
             scope={"keywords": ["布尔"]}),
        _mem("noise", "无关备忘", "办公室绿植每周浇水一次",
             scope={"keywords": ["绿植"]}),
    ]
    tasks = [
        {"goal": "做报表 金额 负数怎么表示", "expected_ids": ["money"]},
        {"goal": "报表 日期格式", "expected_ids": ["date"]},
        {"goal": "布尔值怎么写", "expected_ids": ["bool"]},
    ]
    return items, tasks


def test_paired_eval_and_decide():
    items, tasks = _items_and_tasks()
    strict = {**DEFAULT_STRATEGY, "min_relevance": 0.65, "top_k": 1}
    loose = {**DEFAULT_STRATEGY, "min_relevance": 0.40, "top_k": 5}
    ev = paired_retrieval_eval(items, tasks, strict, loose)
    assert ev["candidate_hits"] >= ev["current_hits"]
    cand = {"changes": {"min_relevance": {"from": 0.65, "to": 0.40}}}
    if ev["verdict"] == "candidate_wins":
        assert decide(cand, ev)["reason_code"] == META_ADOPTED
    # 无对照不生效
    assert decide(cand, None)["action"] == "keep"
    assert decide(cand, {"verdict": "insufficient"})["reason_code"] == \
        META_INSUFFICIENT
    # 回归拒绝
    assert decide(cand, {"verdict": "candidate_regresses"})["reason_code"] == \
        META_ROLLBACK
    assert decide(cand, {"verdict": "no_win"})["reason_code"] == META_REJECTED


def test_run_cycle_adopts_only_on_win_and_archives(tmp_path):
    items, tasks = _items_and_tasks()
    cfg = HarnessConfig(memory_min_relevance=0.65, memory_top_k=1)
    archive = MetaArchive(str(tmp_path / "meta_archive.json"))
    signals_health = {}
    # 未注入信号经 skipped 注入: 直接构造 memories 回归为 0、verified 多
    for m in items:
        m["verified_outcomes"] = 5
    result = run_meta_cycle(
        cfg, items, health=signals_health,
        skipped_reasons={"low_relevance": 12}, tasks=tasks, archive=archive)
    entries = archive.list()
    assert len(entries) == 1
    assert entries[0]["reason_code"] == result["decision"]["reason_code"]
    if result["decision"]["action"] == "adopt":
        assert cfg.memory_strategy["min_relevance"] == 0.60
        assert strategy_from_config(cfg)["top_k"] == 2
    else:  # 没胜出就绝不改现行策略
        assert cfg.memory_strategy == {}
        assert cfg.memory_min_relevance == 0.65


def test_run_cycle_no_win_keeps_strategy(tmp_path):
    items, tasks = _items_and_tasks()
    cfg = HarnessConfig()
    archive = MetaArchive(str(tmp_path / "a.json"))
    result = run_meta_cycle(
        cfg, items, health={}, skipped_reasons={"low_relevance": 12},
        tasks=tasks, archive=archive)
    # 默认策略下期望记忆本就能命中, 候选至多打平 → 不采纳
    assert result["decision"]["action"] in ("keep", "rollback")
    assert cfg.memory_strategy == {}


def test_archive_sample_and_evolution(tmp_path):
    archive = MetaArchive(str(tmp_path / "a.json"))
    cand = {"params": {**DEFAULT_STRATEGY, "top_k": 6},
            "changes": {"top_k": {"from": 5, "to": 6}},
            "rationale": ["r"], "parent_id": "", "signals": {"sample": 9}}
    ev = {"tasks": 3, "current_hits": 1, "candidate_hits": 3,
          "verdict": "candidate_wins", "rows": [{"goal": "x"}]}
    entry = archive.add(cand, ev, {"action": "adopt",
                                   "reason_code": META_ADOPTED},
                        DEFAULT_STRATEGY)
    assert "rows" not in entry["evaluation"]  # 档案不存逐题明细
    assert archive.last_adopted()["id"] == entry["id"]
    assert archive.sample(1, rng=random.Random(1))[0]["id"] == entry["id"]
    evo = archive.evolution()
    assert evo[0]["candidate_hits"] == 3 and evo[0]["action"] == "adopt"
    # 档案文件是合法 JSON 且无密钥形态内容
    raw = (tmp_path / "a.json").read_text(encoding="utf-8")
    json.loads(raw)
    assert "api_key" not in raw


def test_api_meta_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    from fastapi.testclient import TestClient
    from learning_harness.api.app import create_app
    cfg = HarnessConfig(data_dir=str(tmp_path / "data"),
                        workspace_root=str(tmp_path))
    client = TestClient(create_app(cfg))
    r = client.get("/api/meta")
    assert r.status_code == 200
    assert r.json()["strategy"]["top_k"] == 5
    r = client.post("/api/meta/optimize", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["plain"] and body["decision"]["action"] in (
        "adopt", "keep", "rollback")
    home = client.get("/").text
    assert "优化学习方式" in home and "学习方式" in home
    client.close()  # Windows 防锁文件 tmp 清理失败

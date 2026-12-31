# -*- coding: utf-8 -*-
"""创新三候选 + 可靠性/可观测/安全/渠道健康补强(2026-12-31)。"""
from __future__ import annotations

import pytest

from learning_harness.control import ControlQueue
from learning_harness.governance.counterexample import (
    blocked_by, build_counterexample_candidate, narrow_scope, scope_excluded)
from learning_harness.harness.progress import humanize_event
from learning_harness.harness.sensitive import scan_sensitive
from learning_harness.learning.teach_once import (
    build_contract_candidate, clause_completeness, infer_acceptance)
from learning_harness.memory.retriever import Retriever, scope_applies
from learning_harness.providers.routing import RouteStats
from learning_harness.sdk import LearningHarness, LearningHarnessError


def _item(id_, title, content, scope=None, counterexample=None):
    c = {"content": content}
    if counterexample:
        c["counterexample"] = counterexample
    return {"id": id_, "title": title, "content": c,
            "scope": scope or {"keywords": ["会议纪要"]},
            "status": "monitored", "item_type": "convention",
            "verified_outcomes": 0, "regression_count": 0, "usage_count": 0}


class _Repo:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None
                or i["status"] == status]

    def bump_usage(self, _id):
        pass


# ── 反例黑名单 + 纠正边界 ──
def test_counterexample_hard_blocks_candidate():
    bad = _item("m1", "会议纪要标注", "会议纪要每行加【重要】标注")
    black = _item("b1", "不要乱标重要", "不要再这样做: 【重要】",
                  counterexample={"forbidden_terms": ["【重要】"]})
    assert blocked_by(bad, "写会议纪要", [black])["id"] == "b1"
    assert blocked_by(bad, "写购物清单", [black]) is None  # scope 不命中
    r = Retriever(_Repo([bad, black]))
    out = r.retrieve("写一份会议纪要", record_usage=False)
    assert "m1" not in [i["id"] for i in out["injected"]]
    assert any(s["reason"] == "counterexample_blocked"
               for s in out["skipped"])


def test_counterexample_candidate_requires_forbidden():
    with pytest.raises(ValueError):
        build_counterexample_candidate(title="x", forbidden=[],
                                       scope_keywords=["a"],
                                       evidence_refs=["step_1"])
    cand = build_counterexample_candidate(
        title="别用分号", forbidden=["分号分隔"], scope_keywords=["CSV"],
        evidence_refs=["step_1"], reason="下游解析失败")
    assert cand["type"] == "error_lesson"
    assert cand["counterexample"]["hard_filter"] is True


def test_correction_boundary_exclusions():
    scope = narrow_scope({"keywords": ["金额"]}, ["购物清单"])
    assert scope_excluded(scope, "写购物清单金额")
    assert not scope_excluded(scope, "写报表金额")
    assert scope_applies(scope, "写购物清单金额", None) is False
    assert scope_applies(scope, "金额报表", None) is True


# ── 教一次即合同 ──
def test_teach_once_infers_acceptance_and_exit():
    checks = infer_acceptance("记住: 会议纪要每行加【重要】, 金额用千分位")
    kinds = {(c["kind"], c.get("text") or c.get("pattern")) for c in checks}
    assert ("output_contains", "【重要】") in kinds
    assert any(k == "output_regex" for k, _ in kinds)
    cand = build_contract_candidate("以后都这样: 日期用 YYYY-MM-DD 格式",
                                    scope_keywords=["日期"])
    assert cand["contract_clauses"]["exit"]["rollback_regressions"] == 2
    assert clause_completeness(cand)["complete"] is True
    vague = build_contract_candidate("写得好一点")
    assert vague["contract_clauses"]["needs_acceptance"] is True


def test_teach_convention_sdk_enters_trial(tmp_path):
    with LearningHarness(data_dir=str(tmp_path / "d")) as lh:
        out = lh.teach_convention("记住我的惯例: 会议纪要每行加【重要】标注",
                                  scope_keywords=["会议纪要"])
        assert out["completeness"]["has_acceptance"] is True
        assert out["results"][0]["status"] == "monitored"


# ── 惯例包移交信任重验 ──
def test_convention_pack_checksum_and_dedupe(tmp_path):
    with LearningHarness(data_dir=str(tmp_path / "a")) as lh:
        lh.teach_convention("记住: 金额用千分位格式", scope_keywords=["金额"])
        pack = lh.export_conventions()
    assert pack["checksum"] and pack["trust_policy"]
    tampered = {**pack, "items": [{**pack["items"][0],
                                   "content": "被改过的内容"}]}
    with LearningHarness(data_dir=str(tmp_path / "b")) as lh2:
        with pytest.raises(LearningHarnessError):
            lh2.import_conventions(tampered, confirm=True)
        dup = {"items": pack["items"] + pack["items"]}
        out = lh2.import_conventions(dup, confirm=True)
        statuses = [r["status"] for r in out["results"]]
        assert "duplicate_in_pack" in statuses
        assert "monitored" in statuses  # 导入只进试用, 不继承证据


# ── 敏感活提示 ──
def test_sensitive_scan_and_ctl_warning(tmp_path):
    hit = scan_sensitive("把 api_key=abc123 写进文件")
    assert hit["sensitive"] and hit["strong"] and "abc123" not in hit["warning"]
    assert scan_sensitive("写一份会议纪要")["sensitive"] is False
    q = ControlQueue(tmp_path / "data")
    task = q.submit("整理身份证号 110101199001011234 的资料", spawn=False)
    assert task["sensitive_warning"]
    assert q.public(task)["sensitive_warning"]


# ── 可观测性人话 ──
def test_progress_humanizes_new_events():
    assert "黑名单" in humanize_event(
        "memory.counterexample_blocked", {})["text"]
    assert "敏感" in humanize_event(
        "sensitive.warning", {"warning": "含敏感内容"})["text"]
    started = humanize_event("run.started",
                             {"budget_estimate": {"multiplier": 2.5}})
    assert "2.5" in started["detail"]


# ── 渠道健康 ──
def test_route_health_summary():
    stats = RouteStats()
    for _ in range(3):
        stats.record("bad", False, "MODEL_RATE_LIMIT")
    stats.record("good", True)
    health = stats.health_summary(["bad", "good"])
    assert health["healthy"] is True
    assert "bad" in health["summary"] and "熔断" in health["summary"]
    only_bad = stats.health_summary(["bad"])
    assert only_bad["healthy"] is False


# ── 学错退出速度 ──
def test_exit_speed_measurement(cfg):
    from learning_harness.application.run_service import Harness
    h = Harness(cfg)
    gov = h.governance
    assert gov.exit_speed({"verified_outcomes": 0,
                           "regression_count": 0})["regressions_to_exit"] == 2
    assert gov.exit_speed({"verified_outcomes": 5,
                           "regression_count": 0})["regressions_to_exit"] == 3
    assert gov.exit_speed({"verified_outcomes": 0,
                           "regression_count": 2})["already_exitable"] is True
    h.close()

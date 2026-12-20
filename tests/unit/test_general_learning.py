# -*- coding: utf-8 -*-
"""通用学习: 五类学习域分类/跨类型迁移/长期保留/逐类判定。"""
from learning_harness.learning.general import (
    classify_domain, cross_type_tasks, domain_coverage, effective_half_life,
    general_verdict, retention_schedule, tag_candidate)
from learning_harness.memory.typing import decay_factor


def test_classify_five_domains():
    assert classify_domain("函数命名用 snake_case, 代码注释简洁")["domain"] == "code_style"
    assert classify_domain("文章标题简洁, 段落语气正式")["domain"] == "writing"
    assert classify_domain("报错先看日志排查根因")["domain"] == "troubleshooting"
    assert classify_domain("发布流程: 先备份, 然后提交审批")["domain"] == "workflow"
    assert classify_domain("报表金额格式, 负数用括号")["domain"] == "data_format"
    assert classify_domain("hello world")["domain"] is None


def test_tag_candidate_unifies_memory_type():
    out = tag_candidate({"title": "排查", "content": "故障报错先看日志"})
    assert out["domain"] == "troubleshooting"
    assert out["memory_type"] == "error_lesson"


def test_cross_type_tasks_via_principle():
    tasks = cross_type_tasks("报表字段命名统一用英文小写")
    assert tasks and all(t["to_domain"] != "data_format" for t in tasks)
    assert {t["principle"] for t in tasks} == {"naming"}
    assert cross_type_tasks("随便一句话") == []


def test_retention_extends_with_verified():
    assert effective_half_life(180, 0, 0) == 180
    assert effective_half_life(180, 10, 0) > 360
    assert effective_half_life(180, 0, 4) < 180
    item = {"content": {"memory_type": "convention", "domain": "data_format"},
            "verified_outcomes": 3, "created_at": "2026-01-01T00:00:00+00:00"}
    assert retention_schedule(item)["next_review_in_days"] == 16
    import datetime
    now = datetime.datetime(2026, 7, 1, tzinfo=datetime.timezone.utc)
    fresh = dict(item, verified_outcomes=0)
    assert decay_factor(item, now) > decay_factor(fresh, now)


def test_coverage_and_verdict_honest():
    cov = domain_coverage([{"status": "active", "verified_outcomes": 2,
                            "content": {"domain": "writing", "content": "文章"}}])
    assert cov["writing"]["active"] == 1
    full = {d: {"baseline": [0, 4], "candidate": [4, 4]} for d in
            ("code_style", "writing", "troubleshooting", "workflow", "data_format")}
    assert "初步成立" in general_verdict(full)["verdict"]
    ceil = dict(full); ceil["writing"] = {"baseline": [4, 4], "candidate": [4, 4]}
    v = general_verdict(ceil)
    assert v["ceilings"] == ["writing"] and "初步成立" not in v["verdict"]
    assert general_verdict({})["wins"] == 0

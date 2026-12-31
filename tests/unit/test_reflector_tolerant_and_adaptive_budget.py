# -*- coding: utf-8 -*-
"""2026-12-31: 反思 schema 容错抢救 + 默认预算自适应。"""
import asyncio
import json

import pytest

from learning_harness.core.config import HarnessConfig
from learning_harness.harness.adaptive_budget import (complexity_score,
                                                      estimate_budget)
from learning_harness.learning.reflector import (Reflector,
                                                 parse_reflection_output)


def test_parse_salvages_weak_model_deviations():
    raw = """好的，这是反思：
    {"summary": null, "learning_value": "Medium",
     "observations": [{"claim": "写了文件", "claim_type": "fact",
                       "evidence_refs": "step_1"}],
     "hypotheses": null,
     "proposals": {"type": "lesson", "title": "%s",
                   "content": "负数用括号表示",
                   "scope": "报表",
                   "evidence_refs": "result", "counterexamples": "无",}}
    """ % ("长标题" * 100)
    out = parse_reflection_output(raw)
    assert out["learning_value"] == "medium"
    assert out["observations"][0]["claim_type"] == "observed"
    assert out["observations"][0]["evidence_refs"] == ["step_1"]
    assert len(out["proposals"]) == 1
    p = out["proposals"][0]
    assert p["type"] == "error_lesson"
    assert len(p["title"]) <= 200
    assert p["scope"]["keywords"] == ["报表"]
    assert p["evidence_refs"] == ["result"]


def test_parse_drops_only_bad_proposal():
    raw = json.dumps({"learning_value": "高", "proposals": [
        {"type": "convention", "title": "惯例", "content": "日期用 ISO",
         "evidence_refs": ["result"]},
        {"type": "skill", "title": "无步骤技能", "content": "做某事"},
        {"garbage": True},
        "not-a-dict"]}, ensure_ascii=False)
    out = parse_reflection_output(raw)
    assert out["learning_value"] == "high"
    assert len(out["proposals"]) == 2
    assert out["proposals"][1]["type"] == "procedure"  # skill 无步骤降级


def test_parse_still_rejects_non_json():
    with pytest.raises(ValueError):
        parse_reflection_output("完全没有 JSON 的一段话")


def test_reflector_no_retry_needed_for_coercible_output():
    class _P:
        calls = 0

        async def chat(self, messages, overrides=None):
            _P.calls += 1
            return {"content": '{"learning_value":"中","proposals":'
                               '[{"type":"convention","title":"t",'
                               '"content":"负数用括号",'
                               '"evidence_refs":"result",}]}'}
    out = asyncio.run(Reflector(_P()).reflect(
        "[run] task goal: 写报表\nacceptance_outcome=verified_success"))
    assert out["error"] == "" and len(out["proposals"]) == 1
    assert _P.calls == 1  # 容错抢救成功, 不再浪费一次重试


def test_adaptive_budget_small_task_unchanged():
    cfg = HarnessConfig()
    est = estimate_budget("把 a.txt 里的 hello 改成 hi", cfg)
    assert est["multiplier"] == 1.0
    assert est["max_turns"] == cfg.max_turns
    assert est["max_run_tokens"] == cfg.max_run_tokens


def test_adaptive_budget_big_task_scales_with_caps():
    cfg = HarnessConfig()
    goal = ("完整实现一个多文件项目管理系统: 数据库 + 导出 + 测试套件, "
            "逐个处理所有文件, 收集 20 条候选案例做调研报告\n"
            "- a.py\n- b.py\n- c.py\n- d.py\n- e.py\n" + "细节说明。" * 200)
    est = estimate_budget(goal, cfg)
    assert est["multiplier"] > 2.0
    assert est["max_turns"] > cfg.max_turns
    assert est["max_turns"] <= 200 and est["max_tool_calls"] <= 400
    assert est["run_timeout_s"] <= 3600
    assert est["max_run_tokens"] <= 400_000
    assert est["signals"]


def test_adaptive_budget_never_shrinks_and_respects_disable():
    cfg = HarnessConfig(max_turns=300)  # 用户显式配得比上限大
    est = estimate_budget("多文件项目批量重构所有文件 " * 50, cfg)
    assert est["max_turns"] >= 300
    cfg2 = HarnessConfig(adaptive_budget_enabled=False)
    est2 = estimate_budget("多文件项目批量重构所有文件 " * 50, cfg2)
    assert est2["multiplier"] == 1.0
    assert est2["max_turns"] == cfg2.max_turns


def test_adaptive_budget_history_hint():
    cfg = HarnessConfig()
    est = estimate_budget("写个脚本", cfg,
                          history_hint={"max_turns": 100,
                                        "run_timeout_s": 2000})
    assert est["max_turns"] >= 130
    assert est["run_timeout_s"] >= 2600
    assert complexity_score("hi")[0] == 0.0

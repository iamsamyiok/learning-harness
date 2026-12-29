# -*- coding: utf-8 -*-
"""学习链路: 轨迹 → 反思 → 候选校验 → 记忆检索排序。
这里的用例大多来自真实模型暴露的问题(模拟模型永远给出完美输出, 测不出来)。"""
from __future__ import annotations

import json

import pytest

from learning_harness.core import errors
from learning_harness.core.schema import ProposalCandidate, ReflectionOutput
from learning_harness.learning.proposals import (ProposalService, check_proposal_evidence, valid_ref_set)
from learning_harness.learning.skills import BatchInduction
from learning_harness.learning.trajectory import build_trajectory, should_reflect
from learning_harness.memory.retriever import Retriever, is_expired, scope_applies, tokens


# ── 轨迹与可引用编号 ──
def test_call_refs_are_citable_in_the_form_the_trajectory_shows():
    text = ("[run] task goal: g\n[step_1] run.started {}\n[step_2] tool.execution_succeeded {}\n"
            "[call f931db7eb56959df] workspace.list_files status=succeeded args={}\n"
            "[result] status=done\n")
    refs = valid_ref_set(text)
    assert {"step_1", "step_2", "run", "result", "call f931db7eb56959df"} <= refs   # 真实模型就是这样引用的
    assert "step_3" not in refs and "call deadbeef" not in refs


def test_trajectory_header_carries_task_type_and_step_numbers():
    timeline = [{"seq": 3, "event_type": "tool.execution_failed", "payload": {"tool": "workspace.list_files",
                                                                            "result_summary": "x" * 500}}]
    text, refs = build_trajectory(timeline, [{"call_id": "ab12", "tool_name": "workspace.list_files",
                                              "status": "failed", "args": {"subdir": "reports"}}],
                                  "做点事", {"status": "done", "turns": 2}, None, "file_task")
    assert "[run] task_type: file_task" in text and refs == {"run", "result", "step_3"}
    assert "[step_3] tool.execution_failed" in text and "[call ab12] workspace.list_files status=failed" in text
    assert len(text) < 700                                                   # 长输出被截断, 轨迹不会无限膨胀


def test_should_reflect_value_gate():
    ok = {"status": "done", "tool_calls": 1, "model_calls": 2}
    assert should_reflect(ok, {"passed": True}, True, 3) == (False, "low_value_single_step")
    # 单步但 file_contains 确定性核实了产物内容/格式 → 值得反思(惯例沉淀在此)
    artifact = {"passed": True, "checks": [{"name": "file_contains", "passed": True}]}
    assert should_reflect(ok, artifact, True, 3) == (True, "verified_artifact_content")
    assert should_reflect({**ok, "tool_calls": 0}, artifact, True, 3)[0] is False   # 无工具不反思
    exists_only = {"passed": True, "checks": [{"name": "file_exists", "passed": True}]}
    assert should_reflect(ok, exists_only, True, 3) == (False, "low_value_single_step")
    assert should_reflect({**ok, "tool_calls": 4}, {"passed": True}, True, 3)[0] is True      # 多步任务
    assert should_reflect(ok, {"passed": False}, True, 3) == (True, "acceptance_not_passed")
    assert should_reflect(ok, {"passed": None, "outcome": "unverified"}, True, 3) \
        == (False, "unverified_no_reflection")  # 未核实候选合同全拒, 反思纯浪费(0.15.2)
    assert should_reflect({"status": "error", "model_calls": 0}, None, True, 3) == (False, "no_model_response")
    assert should_reflect(ok, {"passed": True}, False, 3) == (False, "reflection_disabled")


# ── 反思输出 schema ──
def test_reflection_schema_keeps_skill_steps():
    """真实事故: 模型按提示给了 steps, 却因 schema 没有该字段 + extra=ignore 被静默丢弃, 技能候选永远过不了校验。"""
    raw = {"summary": "s", "proposals": [{"type": "skill", "title": "t", "content": "c",
                                          "scope": {"task_types": ["file_task"]}, "evidence_refs": ["step_1"],
                                          "steps": [{"tool": "workspace.read_file", "args": {"path": "a"}}]}]}
    parsed = ReflectionOutput.model_validate(raw).model_dump()
    assert parsed["proposals"][0]["steps"][0]["tool"] == "workspace.read_file"
    assert ProposalCandidate.model_validate({**raw["proposals"][0], "junk": 1}).model_dump().get("junk") is None


# ── 候选校验 ──
def test_evidence_checks_name_the_missing_refs():
    refs = {"step_1", "run", "result", "call ab12"}
    assert check_proposal_evidence({"evidence_refs": ["call ab12"], "scope": {"tools": ["x"]}, "content": "c"},
                                   refs)["valid"] is True
    bad = check_proposal_evidence({"evidence_refs": [], "scope": {"tools": ["x"]}, "content": "c",
                                   "dropped_refs": ["call deadbeef"]}, refs)
    assert bad["valid"] is False and "call deadbeef" in bad["problems"][0]
    assert check_proposal_evidence({"evidence_refs": ["step_1"], "scope": {}, "content": "c"}, refs)["problems"] \
        == ["提案没有 scope —— 无适用范围的知识不予登记"]


class _Props:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def create(self, proposal_type, payload, source_refs, run_id, status, validation=None):
        pid = f"prop_{len(self.rows) + 1}"
        self.rows[pid] = {"id": pid, "status": status, "payload": payload, "validation": validation or {}}
        return pid

    def set_status(self, pid, status, validation=None):
        self.rows[pid]["status"] = status

    def list(self, status=None):
        return [r for r in self.rows.values() if not status or r["status"] == status]


class _Mem:
    def __init__(self, items=()):
        self.items = list(items)

    def list_items(self, status=None):
        return self.items

    def add_support(self, item_id, run_id, *a, **k):
        return 5


def _reflection(**prop):
    base = {"type": "rule", "title": "先看目录再写文件", "content": "写之前先 list_files",
            "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]},
            "evidence_refs": ["step_2"], "counterexamples": [], "evidence_level": "E3"}
    return {"summary": "s", "learning_value": "low",
            "observations": [{"claim": "c", "claim_type": "observed", "evidence_refs": ["step_2"]}],
            "hypotheses": [], "proposals": [{**base, **prop}]}


def _service(memory=None):
    # 证据校验类用例用 review 模式隔离合同判定(合同行为另有专测)
    props = _Props()
    return ProposalService(props, memory or _Mem(), valid_refs={"step_1", "step_2", "run", "result"},
                           registered_tools=["workspace.write_file", "workspace.list_files"],
                           learning_mode="review"), props


def test_valid_proposal_becomes_pending_in_review_mode_and_evidence_is_capped_at_e1():
    svc, props = _service()
    out = svc.submit(_reflection(), "run_1")
    assert out[0]["status"] == "pending_review"
    row = props.rows[out[0]["id"]]
    assert row["payload"]["evidence_level"] == "E1"            # 模型自报 E3 → 压到单次运行的上限
    assert row["status"] == "pending_review"


def test_proposal_without_real_evidence_is_rejected():
    svc, props = _service()
    out = svc.submit(_reflection(evidence_refs=["step_99"]), "run_1")
    assert out[0]["status"] == "validation_failed" and "step_99" in out[0]["problems"][0]
    assert props.list(status="pending_review") == []


def test_skill_with_steps_passes_and_skill_without_steps_fails():
    svc, _ = _service()
    steps = [{"tool": "workspace.list_files", "args": {}}, {"tool": "workspace.write_file", "args": {"path": "a"}}]
    assert svc.submit(_reflection(type="skill", steps=steps), "run_1")[0]["status"] == "pending_review"
    no_steps = svc.submit(_reflection(type="skill", title="无步骤技能"), "run_1")[0]
    assert no_steps["status"] == "validation_failed" and "steps" in no_steps["problems"][0]
    ghost = svc.submit(_reflection(type="skill", title="幽灵工具", steps=[{"tool": "shell", "args": {}}]),
                       "run_1")[0]
    assert ghost["status"] == "validation_failed" and "shell" in ghost["problems"][0]


def test_one_bad_observation_fails_closed():
    refl = _reflection()
    refl["observations"].append({"claim": "x", "claim_type": "observed", "evidence_refs": [],
                                 "dropped_refs": ["call nope"]})
    out = _service()[0].submit(refl, "run_1")
    assert out[0]["status"] == "validation_failed"            # 证据不干净 → 整组不放行, 等人来看


def test_duplicate_of_active_memory_merges_support_instead_of_duplicating():
    active = {"id": "mem_1", "status": "active", "title": "先看目录再写文件",
              "content": {"content": "写之前先 list_files"}}
    svc, props = _service(_Mem([active]))
    out = svc.submit(_reflection(), "run_2")
    assert out[0]["status"] == "merged_support" and out[0]["duplicate_of"] == "mem_1"
    assert props.list(status="pending_review") == []       # 不产生第二条几乎一样的记忆


def test_conflict_detection_works_for_chinese_titles():
    from learning_harness.learning.proposals import check_conflict
    opposite = [{"id": "mem_1", "item_type": "constraint", "title": "不要先列出目录, 直接写入文件"},
                {"id": "mem_2", "item_type": "rule", "title": "写入文件前必须先列出目录"}]
    assert check_conflict({"type": "rule", "title": "写入文件前必须先列出目录"}, opposite) == ["mem_1"]
    assert check_conflict({"type": "rule", "title": "计算器表达式不能带变量"}, opposite) == []
    en = [{"id": "mem_3", "item_type": "constraint", "title": "Never overwrite existing files without confirmation"}]
    assert check_conflict({"type": "rule", "title": "Overwrite existing files freely"}, en) == ["mem_3"]


def test_batch_induction_needs_three_distinct_runs_with_the_same_failure():
    induce = BatchInduction(min_support=3)
    fail = {"tool": "workspace.list_files", "code": "FILE_NOT_FOUND", "detail": "文件不存在: reports"}
    assert induce.induce([{"run_id": "r1", "failures": [fail]}, {"run_id": "r2", "failures": [fail]}]) == []
    assert induce.induce([{"run_id": "r1", "failures": [fail, fail, fail]}]) == []   # 同一次运行重复 ≠ 独立运行
    out = induce.induce([{"run_id": f"r{i}", "failures": [fail]} for i in range(4)])
    assert len(out) == 1 and out[0]["type"] == "failure_pattern"
    assert out[0]["evidence_level"] == "E2" and len(out[0]["evidence_runs"]) == 4    # 重复支持最高 E2, 不自动发布


# ── 检索 ──
def test_tokens_handle_english_and_chinese():
    assert tokens("Create NOTES.md") == {"create", "notes", "md"}
    assert "待办" in tokens("写入三条待办事项") and "写入" in tokens("写入三条待办事项")


def test_scope_rules():
    assert scope_applies({"task_types": ["file_task"]}, "anything", "file_task") is True
    assert scope_applies({"task_types": ["file_task"]}, "create a file", "data_analysis") is False
    assert scope_applies({}, "anything", None) is True
    assert scope_applies({"task_types": ["file_task"]}, "在工作区创建文件", None) is False   # 未声明类型: 只能靠关键词
    assert scope_applies({"task_types": [], "tools": [], "preconditions": ["reports"]}, "build reports", None) is True


def test_expiry_and_ranking_dimensions():
    assert is_expired({"expires_at": "2000-01-01T00:00:00Z"}) is True
    assert is_expired({"expires_at": "2999-01-01T00:00:00Z"}) is False
    assert is_expired({}) is False and is_expired({"expires_at": "not-a-date"}) is True
    r = Retriever(_Mem())
    weak = {"id": "a", "title": "t", "content": {"content": "x", "evidence_level": "E1"},
            "verified_outcomes": 0, "regression_count": 0, "support_runs": []}
    strong = {**weak, "id": "b", "content": {"content": "x", "evidence_level": "E3"},
              "verified_outcomes": 9, "support_runs": [1, 2, 3]}
    ranked = {x["id"]: x for x in r.rank([weak, strong], "x")}
    assert ranked["b"]["score"] > ranked["a"]["score"]
    assert set(ranked["a"]["score_parts"]) == {"relevance", "topical", "bm25", "embedding", "recency", "evidence", "utility", "support", "risk_penalty", "type_priority", "weak_injection", "analogy", "graph_bonus", "domain"}  # M2 +topical; M3 +分型优先级/弱注入
    assert ranked["a"]["score_parts"]["utility"] == 0.3875             # 无记录: 效用中性0.5与有用程度混合(未用过不加分)
    risky = {**strong, "id": "c", "regression_count": 2}
    assert r.rank([strong, risky], "x")[0]["id"] == "b"                # 出过回归的记忆被压低



def test_csv_delimiter_applies_only_when_csv_is_write_target():
    """分号惯例: 导出/写 CSV 时适用, 读 CSV 汇总写 txt 时不适用
    (csv 容器词被通用词过滤后的漏注入, 2026-12-30 多记忆共存复测)。"""
    from learning_harness.memory.retriever import csv_delimiter_applies, relevance
    item = {"title": "CSV 文件用分号 ; 分隔字段，不用逗号",
            "content": {"content": "CSV 用分号分隔"}, "scope": {}}
    assert csv_delimiter_applies(item, "把 data.csv 导出成新的 CSV 文件")
    assert csv_delimiter_applies(item, "把结果写入 out.csv")
    assert not csv_delimiter_applies(item, "读 sales.csv 按 name 汇总写入 summary.txt")
    assert relevance(item, "把 data.csv 导出成新的 CSV 文件") >= 0.45
    other = {"title": "金额写成千分位", "content": {"content": "千分位"}, "scope": {}}
    assert not csv_delimiter_applies(other, "导出成 CSV 文件")


def test_scope_summary_concept_bridge_zh_only():
    """2026-12-30 第十族摘要结构: scope task_types=summarize_article 与
    file_task 不符且关键词 token 只命中 1 个, 多记忆库漏注入; 中文
    总结/概括/提炼同义应桥接, 英文 summary.txt 文件名不应桥接。"""
    from learning_harness.memory.retriever import scope_applies
    scope = {"task_types": ["summarize_article"],
             "keywords": ["总结", "summary", "文章", "article", "结构",
                          "structure", "要点", "points"]}
    assert scope_applies(scope, "读 article2.txt，把它总结写入 summary2.md",
                         "file_task")
    assert scope_applies(scope, "概括这篇报道的核心内容写入 digest.md",
                         "file_task")
    assert scope_applies(scope, "提炼主要观点，写成摘要文件", "file_task")
    assert not scope_applies(scope, "把销售金额汇总写入 summary.txt",
                             "file_task")


def test_scope_coding_type_bridges_file_task_classification():
    # 2026-12-30 第十一族代码风格: scope task_types=coding 与自动
    # 分类 file_task 不符、关键词 docstring/类型标注目标里没有,
    # 写函数目标漏注入。声明 coding 且目标写函数/.py 时适用;
    # 非代码目标仍不适用。
    from learning_harness.memory.retriever import scope_applies
    scope = {"task_types": ["python", "coding"],
             "keywords": ["docstring", "类型标注"]}
    assert scope_applies(scope, "实现一个判断质数的函数写入 prime.py",
                         "file_task")
    assert scope_applies(scope, "读 task3.txt 把函数写进 helper.py",
                         "file_task")
    assert not scope_applies(scope, "把 article.txt 总结写入 summary.md",
                             "file_task")

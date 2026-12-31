# -*- coding: utf-8 -*-
"""研究建议 1-7 回归: 结构化 scope/后验/探针/判别门/双通道/失败蒸馏/关系边。"""
from learning_harness.evaluation.probe import (
    probe_case, retention_curve, run_probe_suite)
from learning_harness.governance.contract import evaluate_candidate
from learning_harness.memory.retriever import Retriever, relevance
from learning_harness.memory.structured import (
    beta_posterior, channel_of, channel_order, derive_structured_scope,
    distill_failure_lesson, dual_budget_ok, invalid_condition_hit,
    posterior_decision, predicate_match, relation_edges,
    resolve_relations, selective_gate)


def _item(mid="m1", title="占比惯例", content="占比用百分比两位数",
          keywords=("占比", "百分比"), status="active", **kw):
    item = {"id": mid, "title": title, "status": status,
            "item_type": kw.pop("item_type", "convention"),
            "content": {"content": content, "evidence_level": "E2",
                        **kw.pop("content_extra", {})},
            "scope": {"keywords": list(keywords), **kw.pop("scope_extra", {})},
            "verified_outcomes": kw.pop("verified", 3),
            "regression_count": kw.pop("regressions", 0),
            "usage_count": 3, "support_runs": ["r1", "r2", "r3"]}
    item.update(kw)
    return item


class _Repo:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


# 1. scope 结构化拆分
def test_structured_scope_fields_and_rewrites():
    structured = derive_structured_scope(_item())
    assert structured["predicates"]["concepts"] == ["ratio"]
    assert "通过率" in structured["rewrites"]
    assert structured["action"] and structured["expected_effect"]
    assert structured["invalid_conditions"]


def test_predicate_match_paraphrase_and_relevance_floor():
    item = _item()
    # 改写措辞零字面重叠: 通过率 vs 占比/百分比, 概念同组命中
    assert predicate_match(item, "计算各班通过率并写入 result.txt") >= 0.6
    assert relevance(item, "计算各班通过率并写入 result.txt") >= 0.55
    assert predicate_match(item, "写一首关于秋天的诗") == 0.0


def test_invalid_condition_negation_and_readonly():
    item = _item()
    assert invalid_condition_hit(item, "不要用百分比，直接写小数") is not None
    code = _item(title="Python 代码风格", content="类型标注加中文 docstring",
                 keywords=("python", "代码"))
    assert invalid_condition_hit(code, "读取 t01.py 解释一下") is not None
    assert invalid_condition_hit(code, "新建 t01.py 实现 parse_price") is None


def test_contract_stores_structured_scope():
    decision = evaluate_candidate(
        {"type": "rule", "title": "占比惯例", "content": "占比用百分比两位数",
         "scope": {"keywords": ["占比"]}},
        context={"passed": True, "task_type": "file_task"})
    assert decision["action"] == "publish_trial"
    structured = decision["scope"]["structured"]
    assert structured["predicates"]["concepts"] == ["ratio"]
    assert "通过率" in structured["rewrites"]


# 2. Beta 后验
def test_beta_posterior_calibration():
    clean = beta_posterior(3, 0)
    mixed = beta_posterior(3, 1)
    assert clean["lower"] >= 0.40 > mixed["lower"]
    assert posterior_decision(_item(verified=3, regressions=0))["action"] == "promote"
    assert posterior_decision(_item(verified=3, regressions=1))["action"] == "hold"
    assert posterior_decision(_item(verified=0, regressions=4))["action"] == "retire"
    assert posterior_decision(_item(verified=1, regressions=0))["action"] == "hold"


# 4. 选择性注入与弃权 + 双预算
def test_selective_gate_abstains_on_floor():
    assert selective_gate(0.8)["inject"] is True
    assert selective_gate(0.2)["inject"] is False
    assert selective_gate(0.35, action_applies=True)["inject"] is True
    assert selective_gate(0.2, action_applies=True)["inject"] is False
    assert dual_budget_ok(100, 50, budget_chars=200, budget_tokens=100) is True
    assert dual_budget_ok(100, 100, budget_chars=300, budget_tokens=100) is False


def test_retrieve_abstains_negative_goal():
    retriever = Retriever(_Repo([_item()]))
    result = retriever.retrieve("写一首关于秋天的诗", record_usage=False)
    assert result["injected"] == []
    hit = retriever.retrieve("计算通过率写入 result.txt", record_usage=False)
    assert [i["id"] for i in hit["injected"]] == ["m1"]


# 5. 双通道
def test_dual_channel_order_by_phase():
    strategy = _item("s1")
    case = _item("c1", title="避坑", content="失效条件: x。避免动作: y",
                 item_type="error_lesson")
    assert channel_of(strategy) == "strategy"
    assert channel_of(case) == "case"
    assert [i["id"] for i in channel_order([case, strategy], "start")] == ["s1", "c1"]
    assert [i["id"] for i in channel_order([strategy, case], "retry")] == ["c1", "s1"]


# 6. 失败蒸馏带验证门
def test_failure_distillation_passes_contract_as_trial_only():
    raw = distill_failure_lesson(
        title="导出 CSV 避坑", failure="分隔符用逗号导致列错位 " * 30,
        avoid="导出时用分号分隔", invalid_condition="目标文件含逗号小数",
        scope={"keywords": ["csv", "分隔符"]})
    assert len(raw["content"]) < 400  # 原始轨迹不整段注入
    decision = evaluate_candidate(raw, context={"passed": False})
    assert decision["action"] == "publish_trial"
    assert decision["weak_injection"] is True  # 弱注入, 验证后才转正


# 7. 治理关系边
def test_relation_edges_conflict_requires_supersedes():
    strong = _item("a", verified=5, regressions=0,
                   content_extra={"relations": {"conflicts": ["b"],
                                                "supersedes": ["old"]}})
    weak = _item("b", verified=0, regressions=2)
    old = _item("old")
    needy = _item("c", content_extra={"relations": {"requires": ["missing"]}})
    assert relation_edges(strong)["conflicts"] == ["b"]
    kept, skipped = resolve_relations([strong, weak, old, needy])
    assert [k["id"] for k in kept] == ["a"]
    reasons = {s["id"]: s["reason"] for s in skipped}
    assert reasons["b"] == "relation_conflict_loser"
    assert reasons["old"] == "relation_superseded"
    assert reasons["c"] == "relation_requires_missing"


# 3. 探针协议
def test_probe_suite_tiers_and_retention_curve():
    retriever = Retriever(_Repo([_item()]))
    cases = [
        probe_case("计算占比写入 a.txt", "source", ["m1"]),
        probe_case("计算通过率写入 b.txt", "near", ["m1"]),
        probe_case("统计比例写入 c.txt", "far", ["m1"]),
        probe_case("写一首关于秋天的诗", "negative"),
        probe_case("翻译这段英文", "negative"),
    ]
    suite = run_probe_suite(retriever, cases)
    assert suite["tiers"]["source"]["hit_rate"] == 1.0
    assert suite["tiers"]["near"]["hit_rate"] == 1.0
    assert suite["tiers"]["negative"]["false_injection_rate"] == 0.0
    assert suite["negative_transfer_proxy"] == 0.0
    curve = retention_curve([{"label": "t0", "suite": suite},
                             {"label": "t1", "suite": suite}])
    assert len(curve) == 2 and curve[0]["near_hit"] == 1.0

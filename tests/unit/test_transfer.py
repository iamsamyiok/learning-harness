# -*- coding: utf-8 -*-
"""中/远迁移回归: 类比/概念图/跨字段/跨域/反事实/元学习 + 检索接入。"""
from learning_harness.learning.transfer import (
    analogy_score, build_concept_graph, counterfactual_tasks,
    cross_domain_variants, cross_field_validation, graph_bonus,
    meta_learn_candidate, rule_schema, structure_fingerprint)
from learning_harness.memory.retriever import Retriever


def test_fingerprint_and_analogy():
    a = analogy_score("按项目惯例把金额 -5 写入 salary.txt",
                      "负金额用括号表示, 如 (¥5.00), 写入文件")
    b = analogy_score("按项目惯例把金额 -5 写入 salary.txt",
                      "今天天气晴朗适合散步")
    assert a > 0.5 and b < a
    assert "money" in structure_fingerprint("余额 balance")["value_types"]


def test_concept_graph_and_bonus():
    mems = [{"id": "m1", "title": "金额惯例",
             "content": {"content": "负金额用括号, 金额属于财务格式"}},
            {"id": "m2", "title": "日期惯例",
             "content": {"content": "日期用 DD-Mon-YYYY 格式"}}]
    g = build_concept_graph(mems)
    assert g["nodes"] and g["edges"]
    bonus = graph_bonus("按惯例写金额", g)
    assert bonus.get("m1", 0) > 0 and all(v <= 0.08 for v in bonus.values())


def test_cross_field_validation():
    out = cross_field_validation("负金额用括号表示", ["balance", "余额"])
    fields = {t["field"] for t in out["tasks"]}
    assert "salary" in fields and "balance" not in fields


def test_cross_domain_variants():
    exam = {"task_id": "exam-x", "goal": "把 balance 余额写入 balance.txt",
            "acceptance": {"file_contains": {"path": "balance.txt",
                                             "text": "(¥1.00)"}}}
    vs = cross_domain_variants(exam)
    assert vs and any("salary" in v["goal"] for v in vs)
    assert cross_domain_variants({"task_id": "e", "goal": "散步",
                                  "acceptance": {}}) == []


def test_counterfactual_and_meta():
    tasks = counterfactual_tasks("负数用括号, 日期 DD-Mon-YYYY")
    assert len(tasks) >= 2
    cand = meta_learn_candidate("税率用千分比", ["负金额用括号, 如 (¥5.00)"])
    assert cand["type"] == "convention" and "money" in cand["meta"]["known_types"]
    assert rule_schema("金额如 (¥5.00)")["value_types"]


class _Repo:
    def __init__(self, items): self.items = items
    def list_items(self, status=None):
        return [i for i in self.items if status is None or i["status"] == status]
    def bump_usage(self, _id): pass


def test_retriever_analogy_rescue():
    # 措辞不同但结构同构的金额惯例, 应被类比信号抬回注入
    item = {"id": "m1", "status": "active", "title": "财务数字写法",
            "content": {"content": "负的钱数用括号包起来, 两位小数",
                        "evidence_level": "E2"},
            "scope": {}, "created_at": "2026-12-01",
            "verified_outcomes": 3, "regression_count": 0, "usage_count": 3,
            "support_runs": ["a", "b", "c"]}
    r = Retriever(_Repo([item]), embedding_mode="off")
    out = r.retrieve("按项目惯例把工资 -8000 写入 salary.txt", record_usage=False)
    assert out["injected"], out["skipped"]
    parts = out["injected"][0]["score_parts"]
    assert parts["analogy"] >= 0.6

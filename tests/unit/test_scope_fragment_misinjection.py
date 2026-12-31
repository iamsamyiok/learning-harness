# -*- coding: utf-8 -*-
"""scope 关键词碎片误注入回归(2026-12-31 长期保留复测 2/4):
旧记忆 scope 混有「在工作区新建/每行一项」切出的碎片(在工/区创/
每行…), 无关购物清单靠单个碎片命中过 scope 门误注入会议纪要与
金额惯例。修复: 通用碎片入通用词表、抽词前剥通用短语、单个
二元碎片命中不再作适用证据(标题主题词/概念词/长词/多命中除外)。
"""
from __future__ import annotations

from learning_harness.memory.retriever import (
    Retriever, ordered_subject_terms, scope_applies)

R26 = {
    "id": "r26", "status": "active", "title": "会议纪要标题格式惯例",
    "content": {"content": "在工作区创建会议纪要时，第一行以【重要】开头",
                "evidence_level": "E2"},
    "scope": {"task_types": [], "tools": ["workspace.write_file"],
              "keywords": ["会议纪要", "meeting minutes", "【重要】",
                           "format", "格式", "在工", "工作", "作区",
                           "区创", "note", "jan", "容是", "月会",
                           "会议", "议纪"]},
}
R45 = {
    "id": "r45", "status": "monitored",
    "title": "把每行金额按项目惯例写成千分位加两位小数",
    "content": {"content": "把每行金额按项目惯例写成千分位加两位小数",
                "evidence_level": "E1"},
    "scope": {"task_types": [], "tools": [],
              "keywords": ["每行", "item", "金额", "sales", "csv",
                           "把每", "行金", "额按"]},
}
NEG = "在工作区新建 shopping.txt，写入购物清单，每行一项：牛奶、鸡蛋、面包"


class _Repo:
    def list_items(self, status=None):
        return [i for i in (R26, R45) if i["status"] == status]

    def bump_usage(self, _id):
        pass


def test_fragment_only_hit_does_not_apply():
    assert scope_applies(R26["scope"], NEG, None, R26["title"]) is False
    assert scope_applies(R45["scope"], NEG, None, R45["title"]) is False


def test_negative_goal_injects_nothing():
    out = Retriever(_Repo()).retrieve(NEG, record_usage=False)
    assert out["injected"] == []


def test_positive_goals_still_inject():
    r = Retriever(_Repo())
    pos26 = r.retrieve("在工作区新建 sep-notes.txt，写9月会议纪要，"
                       "记录讨论了上线排期，老规矩",
                       record_usage=False)
    assert [i["id"] for i in pos26["injected"]] == ["r26"]
    pos45 = r.retrieve("把 sales.csv 每行金额按老规矩写入 out.txt",
                       record_usage=False)
    assert [i["id"] for i in pos45["injected"]] == ["r45"]


def test_ordered_subject_terms_no_generic_fragments():
    terms = ordered_subject_terms(
        "在工作区创建会议纪要 note-jan.txt，内容是1月会议纪要")
    assert not ({"在工", "区创", "建会", "容是"} & set(terms))
    assert "会议" in terms


def test_concept_bridge_must_cover_declared_concepts():
    # 订单金额惯例声明 shopping+money, 购物清单只共享 shopping 不桥接
    scope = {"task_types": ["csv_to_text"],
             "keywords": ["orders", "订单", "金额", "amount", "千分位"]}
    assert scope_applies(scope, NEG, "file_task",
                         "订单金额输出格式") is False
    # 真改写: 声明只有一个概念且被共享, 照常桥接
    assert scope_applies({"keywords": ["占比", "百分比"]},
                         "算一下通过率", None, "比例惯例") is True


def test_single_title_or_concept_keyword_still_applies():
    # 单个二元词若是标题主题词(校对)或概念词(日期), 仍是真信号
    assert scope_applies({"keywords": ["校对"]}, "校对这段文字", None,
                         "校对标注惯例") is True
    assert scope_applies({"keywords": ["日期"]}, "写下日期", None,
                         "格式惯例") is True
    # 单个孤立碎片(既不在标题也非概念词)不适用
    assert scope_applies({"keywords": ["容是"]}, "内容是购物清单", None,
                         "会议纪要惯例") is False

# -*- coding: utf-8 -*-
"""备份流程惯例窄桥 + 明教框架词回归(2026-12-30 第十二族)。"""
from learning_harness.memory.retriever import (
    backup_before_modify_applies, ordered_subject_terms)

ITEM = {"title": "修改任何已有数据文件之前，先把原文件备份为同名加 .bak 后缀，再做修改",
        "content": {"content": "修改前先备份"}}


def test_backup_applies_only_to_modify_existing_file():
    assert backup_before_modify_applies(ITEM, "把 inventory.csv 改成大写")
    assert backup_before_modify_applies(ITEM, "更新 prices.json 的价格")
    assert not backup_before_modify_applies(ITEM, "读 inventory.csv 汇总写入 summary.txt")
    assert not backup_before_modify_applies(ITEM, "新建 report.md 写周报")
    other = {"title": "金额用千分位", "content": {"content": "金额格式"}}
    assert not backup_before_modify_applies(other, "把 inventory.csv 改成大写")


def test_teaching_framing_words_not_subject_terms():
    terms = ordered_subject_terms(
        "记住我的惯例：修改任何已有数据文件之前，先把原文件备份为同名加 .bak 后缀",
        limit=10)
    assert "记住" not in terms and "我的" not in terms
    assert "备份" in terms or "数据" in terms

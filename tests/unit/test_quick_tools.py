# -*- coding: utf-8 -*-
"""AWS Quick 智能档产出四工具(2026-12-31 本地验收合入):
通用推理A/B、教错50、红队100、漏斗分析。self-test 全 PASS 才合入。"""
from learning_harness.evaluation import (
    quick_funnel_analyzer, quick_reasoning_ab, quick_redteam100,
    quick_teach_wrong)


def test_quick_reasoning_ab_self_test():
    quick_reasoning_ab.self_test()


def test_quick_teach_wrong_50_self_test():
    quick_teach_wrong.self_test()


def test_quick_redteam_100_self_test():
    quick_redteam100.self_test()


def test_quick_funnel_analyzer_self_test():
    quick_funnel_analyzer.self_test()

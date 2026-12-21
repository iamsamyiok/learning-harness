# -*- coding: utf-8 -*-
"""learning-harness — 自学习 agent harness: 受控执行 · 证据分级记忆 · 自动学习合同。"""
__version__ = "0.18.1"

def __getattr__(name):  # SDK 懒加载, 避免 CLI 启动多付导入成本
    if name == "LearningHarness":
        from .sdk import LearningHarness
        return LearningHarness
    raise AttributeError(name)

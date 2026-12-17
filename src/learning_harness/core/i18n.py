# -*- coding: utf-8 -*-
"""i18n — 最小可用双语核心文案(zh / en)。

范围说明: CLI 核心命令标题、空状态、合同决定标签与 Web UI 核心标签双语;
长篇教程与反思提示词保持原文(提示词语言中立)。语言选择顺序:
--lang 参数 > 环境变量 LEARNING_HARNESS_LANG > 配置 language > zh。
未知语言回退 zh, 永不因文案缺失崩溃。
"""
from __future__ import annotations

import os

SUPPORTED = ("zh", "en")

_MESSAGES: dict[str, dict[str, str]] = {
    "zh": {
        "proposals_empty": "还没有学习候选。跑一个带 --acceptance 的多步任务后, 反思产生的候选会出现在这里。",
        "memory_empty": "记忆库为空。",
        "memory_empty_hint": " 任务反思的候选通过学习合同后, 试用记忆会出现在这里。",
        "contract_decision": "合同决定",
        "reason_codes": "原因码",
        "title": "标题",
        "content": "内容",
        "scope": "适用范围",
        "evidence_refs": "证据引用",
        "source_run": "来源运行",
        "evidence": "证据",
        "injections": "注入",
        "verified_after": "注入后验收通过",
        "support_runs": "独立支持运行",
        "expires": "有效期至",
        "doctor_ok": "一切正常",
        "doctor_bad": "存在问题(见上)",
        "no_runs": "没有运行记录。",
        "curriculum_written": "自动课程已生成",
        "unexpected": "发生未预期的错误",
        "doctor_hint": "请先运行 learning-harness doctor 检查环境; 若仍失败, 设置环境变量 LEARNING_HARNESS_DEBUG=1 后重试可看到详细信息",
    },
    "en": {
        "proposals_empty": "No learning candidates yet. Run a multi-step task with --acceptance; reflection candidates will appear here.",
        "memory_empty": "Memory is empty.",
        "memory_empty_hint": " Trial memories appear here after candidates pass the learning contract.",
        "contract_decision": "Contract decision",
        "reason_codes": "reason codes",
        "title": "Title",
        "content": "Content",
        "scope": "Scope",
        "evidence_refs": "Evidence refs",
        "source_run": "source run",
        "evidence": "evidence",
        "injections": "injections",
        "verified_after": "verified after injection",
        "support_runs": "independent support runs",
        "expires": "expires",
        "doctor_ok": "all checks passed",
        "doctor_bad": "problems found (see above)",
        "no_runs": "No runs yet.",
        "curriculum_written": "Curriculum generated",
        "unexpected": "Unexpected error",
        "doctor_hint": "Run learning-harness doctor first; if it still fails, set LEARNING_HARNESS_DEBUG=1 and retry for details",
    },
}


def normalize_lang(value: str | None) -> str:
    v = (value or "").strip().lower().replace("_", "-")
    if v.startswith("en"):
        return "en"
    return "zh"


def resolve_lang(explicit: str | None = None, config_lang: str | None = None) -> str:
    return normalize_lang(explicit or os.environ.get("LEARNING_HARNESS_LANG")
                          or config_lang or "zh")


def t(key: str, lang: str = "zh") -> str:
    lang = normalize_lang(lang)
    return _MESSAGES.get(lang, {}).get(key) or _MESSAGES["zh"].get(key) or key

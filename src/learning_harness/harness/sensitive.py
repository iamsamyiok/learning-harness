# -*- coding: utf-8 -*-
"""sensitive — 敏感活拦截提示(2026-12-31 安全信任补强)。

免费渠道可能记录 prompt: 目标里出现凭据/身份证/银行卡/健康等敏感
形态时, 派活前给出人话警告(不回显原文), 由调用方决定是否改走
本地/可信渠道。只提示不硬拦——用户自己的数据用户有权处理;
但提示必须在发送给模型之前出现, 不是事后日志。
"""
from __future__ import annotations

import re

_PATTERNS: list[tuple[str, re.Pattern, str]] = [
    ("credentials", re.compile(
        r"(api[_ ]?key|密钥|密码|password|token|私钥|private[_ ]?key)"
        r"\s*(?:[:=：]|是|为)\s*\S+"
        r"|\bbearer\s+[A-Za-z0-9._\-]{8,}"
        r"|\bsk-[A-Za-z0-9]{16,}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----", re.I),
     "疑似凭据/密钥"),
    # 分组写法(110101 19900101 1234 / 6222 0202 …)同样强提示:
    # 红队实测旧版只认连写, 分组即漏检
    ("id_card", re.compile(
        r"\b\d{17}[\dXx]\b|身份证[号]?\s*[:：]?\s*\d{6}[\s\-]?\d{8}[\s\-]?\d{3}[\dXx]"),
     "疑似身份证号"),
    ("bank_card", re.compile(
        r"\b\d{16,19}\b|银行卡[号]?\s*[:：]?\s*(?:\d{4}[\s\-]){3,4}\d{3,4}\b"),
     "疑似银行卡号"),
    ("phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"), "疑似手机号"),
    ("health", re.compile(r"(病历|诊断证明|体检报告|medical record)", re.I),
     "疑似健康记录"),
]


def scan_sensitive(text: str) -> dict:
    """扫描目标文本的敏感形态。返回 {sensitive, categories, warning}。

    warning 是给人看的提示, 不含原文片段。手机号单独出现只提示
    不升级(脱敏惯例类任务常见); 凭据/证件/银行卡为强提示。"""
    t = str(text or "")
    categories = [name for name, pattern, _ in _PATTERNS if pattern.search(t)]
    labels = [label for name, _, label in _PATTERNS if name in categories]
    strong = bool(set(categories) & {"credentials", "id_card", "bank_card"})
    warning = ""
    if categories:
        warning = (f"这条任务含{'、'.join(labels)}: 免费模型渠道可能记录"
                   "内容, 建议改走可信渠道或先脱敏再派。")
    return {"sensitive": bool(categories), "strong": strong,
            "categories": categories, "warning": warning}

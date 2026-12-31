# -*- coding: utf-8 -*-
"""teach_once — 教一次即合同(创新试点候选 1, 2026-12-31)。

口述惯例 → 带验收/退出条款的合同候选: 不再只存一句规则等反思器
猜验收, 而是确定性反推验收标准(标记/分隔符/千分位/日期格式/文件名/
显式验收句), 写进 content.contract_clauses; 退出条款写死(回归 2 次
回滚、试用 TTL、注入上限), 与 governance 生命周期同一口径。
候选仍走学习合同准入(user_confirmed 只进 E1 试用), 不绕过闸门。
反推不出验收时 clauses.acceptance=[] 并标注 needs_acceptance,
诚实暴露缺口, 不编造检查。
"""
from __future__ import annotations

import hashlib
import re

_MARKER_RE = re.compile(r"【([^】]{1,12})】")
_FILE_RE = re.compile(r"([\w\-一-鿿]+\.(?:md|txt|csv|json|html?|py))\b", re.I)
_EXPLICIT_RE = re.compile(r"(?:验收|检查)[:：]\s*(.+)$")


def infer_acceptance(text: str) -> list[dict]:
    """从口述惯例确定性反推验收标准(与 evaluation.acceptance 同形)。"""
    t = str(text or "")
    out: list[dict] = []
    for marker in _MARKER_RE.findall(t):
        out.append({"kind": "output_contains", "text": f"【{marker}】",
                    "source": "marker"})
    if "分号" in t or "semicolon" in t.lower():
        out.append({"kind": "output_contains", "text": ";",
                    "source": "delimiter"})
    if "千分位" in t or "thousand" in t.lower():
        out.append({"kind": "output_regex",
                    "pattern": r"\d{1,3}(,\d{3})+(\.\d+)?",
                    "source": "thousands"})
    if re.search(r"YYYY[-/年]MM|年-月-日|日期.*格式|format.*date", t, re.I):
        out.append({"kind": "output_regex", "pattern": r"\d{4}-\d{2}-\d{2}",
                    "source": "date_format"})
    for fname in _FILE_RE.findall(t):
        out.append({"kind": "file_exists", "path": fname, "source": "file"})
    m = _EXPLICIT_RE.search(t)
    if m:
        out.append({"kind": "output_contains", "text": m.group(1).strip()[:80],
                    "source": "explicit"})
    # 去重(同 kind+text/pattern/path 只留一条)
    seen, deduped = set(), []
    for item in out:
        key = (item["kind"], item.get("text") or item.get("pattern")
               or item.get("path"))
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped


def _clean_title(text: str) -> str:
    t = re.sub(r"^(记住我的惯例|记住|请记住|以后都|惯例)[:：，,]?\s*", "",
               str(text or "").strip())
    return (t.split("。")[0].strip() or "用户口述惯例")[:60]


def build_contract_candidate(text: str, *, evidence_refs: list[str] | None = None,
                             acceptance: list[dict] | None = None,
                             scope_keywords: list[str] | None = None) -> dict:
    """口述 → 合同候选。acceptance 给定时用给定的(派活方定死优先)。"""
    body = str(text or "").strip()
    if not body:
        raise ValueError("教一次即合同需要口述内容")
    checks = acceptance if acceptance is not None else infer_acceptance(body)
    clauses = {
        "acceptance": checks,
        "needs_acceptance": not checks,
        "exit": {"rollback_regressions": 2, "trial_ttl_days": 30,
                 "trial_max_injections": 20},
        "source": "teach_once",
    }
    ref = "teach:" + hashlib.sha256(body.encode("utf-8")).hexdigest()[:12]
    return {
        "type": "convention",
        "title": _clean_title(body),
        "content": body,
        "scope": {"keywords": [str(k) for k in (scope_keywords or [])
                               if str(k).strip()]},
        "evidence_refs": list(evidence_refs or [ref]),
        "evidence_level": "E1",
        "contract_clauses": clauses,
    }


def clause_completeness(candidate: dict) -> dict:
    """合同完整性自检: 验收/退出/范围三项齐全才算完整合同。"""
    clauses = candidate.get("contract_clauses") or {}
    scope = candidate.get("scope") or {}
    checks = {
        "has_acceptance": bool(clauses.get("acceptance")),
        "has_exit": bool(clauses.get("exit")),
        "has_scope": bool(scope.get("keywords")),
    }
    return {**checks, "complete": all(checks.values())}

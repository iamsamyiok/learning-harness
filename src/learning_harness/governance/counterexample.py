# -*- coding: utf-8 -*-
"""counterexample — 反例黑名单 + 纠正边界(创新试点候选 3, 2026-12-31)。

失败沉淀为硬约束: 黑名单条目(content.counterexample)声明
forbidden_terms(禁止再出现的写法/做法)与适用 scope; 检索时目标命中
scope 且候选记忆含 forbidden_terms → 硬过滤(counterexample_blocked),
不再靠弱注入提醒模型自觉。黑名单本身仍以 error_lesson 弱注入作参考。

纠正边界: 用户纠正一条惯例时不整条删除, 而是给 scope 加 exclusions
(最小收缩): 目标含 exclusion 词时该惯例不注入, 其余场景照常。
scope_applies 对 exclusions 硬判定(见 memory/retriever.py)。
"""
from __future__ import annotations

import copy


def is_counterexample(item: dict) -> bool:
    content = item.get("content") or {}
    return bool(content.get("counterexample"))


def forbidden_terms(item: dict) -> list[str]:
    content = item.get("content") or {}
    ce = content.get("counterexample")
    if isinstance(ce, dict):
        terms = ce.get("forbidden_terms") or []
    else:
        terms = content.get("forbidden_terms") or []
    return [str(t).strip() for t in terms if str(t).strip()]


def _scope_hits(item: dict, goal_text: str) -> bool:
    """黑名单 scope 是否命中目标: 无 keywords=全域; 有则任一词面命中。"""
    scope = item.get("scope") or {}
    keys = [str(k).strip() for k in (scope.get("keywords") or [])
            if str(k).strip()]
    if not keys:
        return True
    goal = (goal_text or "").lower()
    return any(k.lower() in goal for k in keys)


def blocked_by(candidate: dict, goal_text: str,
               blacklist: list[dict]) -> dict | None:
    """候选是否被某条黑名单硬过滤。返回命中的黑名单条目或 None。

    只拦非黑名单候选; forbidden_terms 出现在候选标题/内容即拦
    (那正是会把错误写法重新注入的载体)。"""
    if is_counterexample(candidate):
        return None
    doc = (f"{candidate.get('title', '')} "
           f"{(candidate.get('content') or {}).get('content', '')}").lower()
    for entry in blacklist:
        if entry.get("id") == candidate.get("id"):
            continue
        if not _scope_hits(entry, goal_text):
            continue
        if any(t.lower() in doc for t in forbidden_terms(entry)):
            return entry
    return None


def build_counterexample_candidate(*, title: str, forbidden: list[str],
                                   scope_keywords: list[str],
                                   evidence_refs: list[str],
                                   reason: str = "") -> dict:
    """失败 → 黑名单候选(error_lesson, 仍走学习合同准入)。

    forbidden 不能为空: 没有明确禁止项的黑名单只是情绪, 合同不收。"""
    terms = [str(t).strip() for t in forbidden if str(t).strip()]
    if not terms:
        raise ValueError("反例黑名单必须声明 forbidden_terms(禁止再出现的做法)")
    return {
        "type": "error_lesson",
        "title": str(title)[:200],
        "content": (f"不要再这样做: {'、'.join(terms)}。"
                    + (f"原因: {reason}" if reason else "")),
        "scope": {"keywords": [str(k) for k in scope_keywords if str(k).strip()]},
        "evidence_refs": list(evidence_refs),
        "counterexample": {"forbidden_terms": terms, "reason": reason,
                           "hard_filter": True},
    }


def narrow_scope(scope: dict | None, exclusion_terms: list[str]) -> dict:
    """纠正边界最小收缩: 给 scope 加 exclusions, 不动 keywords 本身。

    已有 exclusions 合并去重; 返回新 dict 不污染入参。"""
    out = copy.deepcopy(scope or {})
    existing = [str(x) for x in (out.get("exclusions") or [])]
    for term in exclusion_terms:
        t = str(term).strip()
        if t and t not in existing:
            existing.append(t)
    if existing:
        out["exclusions"] = existing
    return out


def scope_excluded(scope: dict | None, goal_text: str) -> bool:
    """目标命中 scope.exclusions 任一词 → 该记忆不适用(纠正边界)。"""
    exclusions = [str(x).strip() for x in ((scope or {}).get("exclusions")
                                           or []) if str(x).strip()]
    if not exclusions:
        return False
    goal = (goal_text or "").lower()
    return any(x.lower() in goal for x in exclusions)

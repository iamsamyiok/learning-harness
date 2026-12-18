# -*- coding: utf-8 -*-
"""distill — 技能蒸馏与信用分配(M5 可行范围)。

技能蒸馏: 成功轨迹 → 声明式技能候选(复用 skill_library, 仍走合同),
并附每步工具的信用分(成功/失败占比), 低信用步骤在候选里标注。
信用分配: 对已注入记忆按 verified/regressions/usage 计算信用与处置
建议(复用 advanced.credit_decision), 汇总成报告供仪表盘/调参使用。
不做梯度式信用分配——本地确定性统计是当前可行范围, 如实标注。
"""
from __future__ import annotations

from collections import Counter

from ..memory.advanced import credit_decision, utility_score
from ..memory.typing import canonical_type
from .skill_library import skill_candidate_from_trajectory


def tool_credit(tool_calls: list[dict]) -> dict:
    """每种工具的信用: 成功率与调用数(失败步骤不进技能, 但计入信用)。"""
    total: Counter = Counter()
    ok: Counter = Counter()
    for call in tool_calls or []:
        tool = str(call.get("tool_name") or call.get("tool") or "").strip()
        if not tool:
            continue
        total[tool] += 1
        if call.get("status") in ("succeeded", "success", "done", None):
            ok[tool] += 1
    return {tool: {"calls": total[tool], "succeeded": ok[tool],
                   "credit": round(ok[tool] / total[tool], 3)}
            for tool in sorted(total)}


def distill_skill(*, title: str, goal: str, tool_calls: list[dict],
                  passed: bool | None, valid_refs: set[str],
                  evidence_refs: list[str], task_type: str = "",
                  acceptance: dict | None = None,
                  namespace: str = "default") -> dict:
    """蒸馏一条技能候选 + 信用标注。未验证成功不蒸馏(fail-closed)。"""
    credit = tool_credit(tool_calls)
    if passed is not True:
        return {"candidate": None, "tool_credit": credit,
                "reason": "轨迹未确定性验收通过, 不蒸馏技能"}
    cand = skill_candidate_from_trajectory(
        title=title, goal=goal, tool_calls=tool_calls, task_type=task_type,
        evidence_refs=evidence_refs, acceptance=acceptance,
        namespace=namespace)
    if cand is None:
        return {"candidate": None, "tool_credit": credit,
                "reason": "轨迹无成功工具步骤或无证据, 不蒸馏技能"}
    cand["type"] = "procedure"
    low = [t for t, c in credit.items() if c["credit"] < 0.5]
    if low:
        cand["counterexamples"] = list(cand.get("counterexamples") or []) + [
            f"工具 {', '.join(low)} 在轨迹中信用低(<0.5), 步骤需谨慎"]
    return {"candidate": cand, "tool_credit": credit,
            "steps": [s["tool"] for s in cand["steps"]]}


def credit_report(memories: list[dict]) -> dict:
    """记忆信用分配报告: 每条效用/处置建议 + 按类型汇总。"""
    rows = []
    by_type: dict[str, dict] = {}
    for m in memories or []:
        if m.get("status") not in ("active", "monitored"):
            continue
        decision = credit_decision(m)
        mtype = canonical_type(item=m)
        row = {"id": m["id"], "title": m.get("title", ""),
               "memory_type": mtype, "status": m["status"],
               "utility": utility_score(
                   m.get("verified_outcomes", 0) or 0,
                   m.get("regression_count", 0) or 0,
                   m.get("usage_count", 0) or 0,
                   len(m.get("support_runs", []) or [])),
               "verified": m.get("verified_outcomes", 0) or 0,
               "regressions": m.get("regression_count", 0) or 0,
               "injections": m.get("usage_count", 0) or 0,
               "action": decision["action"]}
        rows.append(row)
        slot = by_type.setdefault(mtype, {"count": 0, "utility_sum": 0.0,
                                          "verified": 0, "regressions": 0})
        slot["count"] += 1
        slot["utility_sum"] += row["utility"]
        slot["verified"] += row["verified"]
        slot["regressions"] += row["regressions"]
    for slot in by_type.values():
        slot["avg_utility"] = round(slot.pop("utility_sum") / slot["count"], 3)
    rows.sort(key=lambda r: -r["utility"])
    return {"memories": rows, "by_type": by_type,
            "note": "信用为确定性统计(验证/回归/注入), 非梯度信用分配"}

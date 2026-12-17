# -*- coding: utf-8 -*-
"""skill_library — 程序性技能沉淀(对标 Voyager 技能库 / LangMem procedural)。

从成功轨迹的工具调用序列提炼声明式技能候选(步骤、适用范围、验收方式),
仍走自动学习合同治理: 试用、成功率跟踪、回归回滚。技能不含可执行代码,
只引用已注册工具; 高风险工具步骤会被合同拒绝。
"""
from __future__ import annotations


def skill_candidate_from_trajectory(*, title: str, goal: str, tool_calls: list[dict],
                                    task_type: str = "", evidence_refs: list[str] | None = None,
                                    acceptance: dict | None = None,
                                    namespace: str = "default") -> dict | None:
    """成功轨迹 → 技能候选 dict(可直接喂 ProposalService.submit 的 proposals)。

    只保留成功执行的工具步骤并去重连续重复; 无步骤或无证据时返回 None(fail-closed)。"""
    steps = []
    for call in tool_calls or []:
        if call.get("status") not in ("succeeded", "success", "done", None):
            continue
        tool = str(call.get("tool_name") or call.get("tool") or "").strip()
        if not tool:
            continue
        if steps and steps[-1]["tool"] == tool:
            continue
        steps.append({"tool": tool})
    if not steps or not evidence_refs:
        return None
    scope: dict = {"tools": sorted({s["tool"] for s in steps}),
                   "namespace": namespace or "default"}
    if task_type:
        scope["task_types"] = [task_type]
    verify = ""
    if acceptance:
        verify = "验收方式: " + ", ".join(sorted(acceptance.keys()))
    return {
        "type": "skill",
        "title": title[:200],
        "content": f"目标「{goal[:160]}」的已验证做法: 按步骤顺序调用工具完成同类任务。{verify}",
        "scope": scope,
        "steps": steps,
        "evidence_refs": list(evidence_refs),
        "evidence_level": "E1",
        "counterexamples": ["工具或工作区状态不同时步骤可能不适用, 仍需确定性验收"],
    }


def skill_stats(memories: list[dict]) -> list[dict]:
    """技能库成功率跟踪: 每条技能记忆的注入/成功/回归/效用。"""
    from ..memory.advanced import utility_score
    out = []
    for m in memories:
        if m.get("item_type") != "skill":
            continue
        verified = m.get("verified_outcomes", 0) or 0
        regressions = m.get("regression_count", 0) or 0
        total = verified + regressions
        out.append({
            "id": m.get("id"), "title": m.get("title"), "status": m.get("status"),
            "version": (m.get("content") or {}).get("version"),
            "injections": m.get("usage_count", 0) or 0,
            "verified": verified, "regressions": regressions,
            "success_rate": round(verified / total, 3) if total else None,
            "utility": utility_score(verified, regressions,
                                     m.get("usage_count", 0) or 0,
                                     len(m.get("support_runs", []) or [])),
            "steps": [s.get("tool") for s in
                      ((m.get("content") or {}).get("skill") or {}).get("steps", [])
                      if isinstance(s, dict)],
        })
    return out

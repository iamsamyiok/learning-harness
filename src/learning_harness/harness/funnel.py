# -*- coding: utf-8 -*-
"""funnel — 端到端成功率漏斗台账(2026-12-31 Quick 评审项2)。

长链成功率被各环节失败连乘拉低, 但此前只有终态成败, 不知道
漏在哪一环。现按环节(检索→循环→策略门→工具→预算→验收→反思→
学习合同)从标准化事件流分类计数: 进入/失败/失败类别
(空响应/反思 schema/误注入/scope 措辞/限速/超时/工具失败…)。
纯函数分类 + 台账聚合; 样本不足明说不下结论。无人工确认环节。
"""
from __future__ import annotations

STAGES = ("retrieval", "loop", "policy", "tools", "budget",
          "acceptance", "reflection", "contract")

_STAGE_OF = [
    ("retrieval", ("phase.retrieving", "memory.retrieved",
                   "graph.retrieved", "memory.counterexample_blocked")),
    ("policy", ("permission.checked", "approval.requested",
                "approval.decided", "approval.auto_approved",
                "tool.blocked_by_hook", "tool.replay_blocked")),
    ("tools", ("tool.proposed", "tool.execution_started",
               "tool.execution_succeeded", "tool.execution_failed",
               "tool.execution_uncertain", "tool.executed")),
    ("budget", ("context.trimmed", "model.retry_wait", "tool.web_budget")),
    ("acceptance", ("phase.checking", "evaluation.completed")),
    ("reflection", ("reflection.queued", "phase.reflecting",
                    "reflection.completed", "reflection.skipped")),
    ("contract", ("proposal.created", "contract.lifecycle",
                  "learning.decision")),
    ("loop", ("run.started", "model.requested", "model.responded",
              "model.failed", "model.failover", "action.parsed",
              "action.rejected", "action.salvaged", "action.parse_degraded",
              "run.completed", "run.failed", "run.stalled",
              "run.repair_retry", "run.zero_tool_guard")),
]

_FAIL_TYPES = {
    "tool.execution_failed", "tool.execution_uncertain",
    "tool.blocked_by_hook", "tool.replay_blocked",
    "model.failed", "action.rejected", "run.failed", "run.stalled",
    "memory.counterexample_blocked",
}


def _stage_of(event_type: str) -> str | None:
    for stage, types in _STAGE_OF:
        if event_type in types:
            return stage
    return None


def _category(event_type: str, data: dict) -> str:
    code = str(data.get("code") or data.get("error_code") or "")
    reason = str(data.get("reason") or data.get("reason_code") or "")
    blob = f"{code} {reason}".upper()
    if "EMPTY" in blob:
        return "empty_response"
    if "RATE_LIMIT" in blob or "QUOTA" in blob:
        return "rate_limit"
    if "TIMEOUT" in blob:
        return "timeout"
    if "SCHEMA" in blob or "PARSE" in blob:
        return "reflection_schema" if event_type.startswith("reflection") \
            else "parse"
    if event_type == "memory.counterexample_blocked":
        return "misinjection_blocked"
    if "SCOPE" in blob:
        return "scope_wording"
    if event_type.startswith("tool."):
        return "tool_failure"
    if event_type.startswith("permission") or event_type.startswith("approval"):
        return "policy_deny"
    if event_type.startswith("reflection"):
        return "reflection_failure"
    return "other"


def funnel_from_events(events: list[dict],
                       result: dict | None = None) -> dict:
    """标准化事件(lh.event/1 或内部 {type,data}) → 每环节漏斗。

    entered=该环节出现过事件的任务计 1(按任务聚合时才有意义);
    failures=失败事件数; categories=失败类别计数。"""
    result = result or {}
    out = {s: {"entered": 0, "failures": 0, "categories": {}}
           for s in STAGES}
    seen = set()
    for ev in events or []:
        etype = str(ev.get("type") or ev.get("event_type") or "")
        data = ev.get("data") or ev.get("payload") or {}
        if not isinstance(data, dict):
            data = {}
        stage = _stage_of(etype)
        if not stage:
            continue
        if stage not in seen:
            out[stage]["entered"] = 1
            seen.add(stage)
        failed = etype in _FAIL_TYPES or (
            etype == "permission.checked"
            and data.get("decision") == "deny") or (
            etype == "evaluation.completed"
            and data.get("outcome") not in ("verified_success", "", None)) or (
            etype == "reflection.skipped"
            and "schema" in str(data.get("reason") or "").lower()) or (
            etype == "model.failover")
        if failed:
            out[stage]["failures"] += 1
            cat = _category(etype, data)
            out[stage]["categories"][cat] = \
                out[stage]["categories"].get(cat, 0) + 1
    # 终态验收失败但事件流缺失时补记, 不藏失败
    if result.get("outcome") in ("unverified", "failed") \
            and not out["acceptance"]["entered"]:
        out["acceptance"]["entered"] = 1
        out["acceptance"]["failures"] += 1
        out["acceptance"]["categories"]["acceptance_failed"] = 1
    return out


def summarize_funnel(rows: list[dict]) -> dict:
    """台账行聚合漏斗: 每环节进入任务数/有失败任务数/失败率/类别。

    n<5 明说不下结论(与任务台账同一口径)。"""
    agg = {s: {"entered_tasks": 0, "failed_tasks": 0,
               "failure_events": 0, "categories": {}} for s in STAGES}
    for row in rows or []:
        funnel = row.get("funnel") or {}
        for stage in STAGES:
            cell = funnel.get(stage) or {}
            if cell.get("entered"):
                agg[stage]["entered_tasks"] += 1
            if cell.get("failures"):
                agg[stage]["failed_tasks"] += 1
                agg[stage]["failure_events"] += int(cell["failures"])
            for cat, n in (cell.get("categories") or {}).items():
                agg[stage]["categories"][cat] = \
                    agg[stage]["categories"].get(cat, 0) + int(n)
    for stage in STAGES:
        a = agg[stage]
        a["failure_rate"] = (round(a["failed_tasks"] / a["entered_tasks"], 3)
                             if a["entered_tasks"] else None)
    total = len(rows or [])
    worst = max(STAGES, key=lambda s: (agg[s]["failure_rate"] or 0,
                                       agg[s]["failed_tasks"]))
    if total < 5:
        verdict = f"样本 {total} 不足 5, 漏斗只记录不下结论"
    elif agg[worst]["failed_tasks"] == 0:
        verdict = "各环节暂无失败记录"
    else:
        verdict = (f"漏得最多: {worst} 环节失败率 "
                   f"{agg[worst]['failure_rate']:.0%}"
                   f"({agg[worst]['failed_tasks']}/"
                   f"{agg[worst]['entered_tasks']} 任务)")
    return {"tasks": total, "stages": agg, "verdict": verdict}

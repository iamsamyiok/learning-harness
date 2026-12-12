# -*- coding: utf-8 -*-
"""trajectory — 把一次运行的事件整理成带可引用编号的轨迹文本(反思器的唯一输入)。"""
from __future__ import annotations

import json


def build_trajectory(timeline: list[dict], tool_calls: list[dict], goal: str,
                     result: dict, evaluation: dict | None = None,
                     task_type: str = "") -> tuple[str, set[str]]:
    """返回 (轨迹文本, 可被引用的编号集合)。编号形如 step_12 / call <id> / run / result。"""
    lines = ["[run] task goal: " + goal[:500]]
    if task_type:
        lines.append(f"[run] task_type: {task_type}")   # 反思器据此写 scope, 不要自创任务类型名
    valid = {"run"}
    for ev in timeline:
        ref = f"step_{ev['seq']}"
        valid.add(ref)
        payload = ev.get("payload") or {}
        compact = {k: v for k, v in payload.items()
                   if k in ("tool", "decision", "reason", "status", "code", "attempt",
                            "latency_ms", "dropped", "streak", "question", "note")}
        if "result_summary" in payload:
            compact["result_summary"] = str(payload["result_summary"])[:200]
        if "reply" in payload:
            compact["reply"] = str(payload["reply"])[:300]
        lines.append(f"[{ref}] {ev['event_type']} {json.dumps(compact, ensure_ascii=False, default=str)}")
    for tc in tool_calls:
        args = {k: (v[:120] + "…" if isinstance(v, str) and len(v) > 120 else v)
                for k, v in (tc.get("args") or {}).items()}
        lines.append(f"[call {tc['call_id']}] {tc['tool_name']} status={tc['status']} "
                     f"args={json.dumps(args, ensure_ascii=False, default=str)}")
    valid.add("result")
    lines.append(f"[result] status={result.get('status')} turns={result.get('turns')} "
                 f"tool_calls={result.get('tool_calls')} error_code={result.get('error_code', '')}")
    if evaluation is not None:
        lines.append(f"[result] acceptance_outcome={evaluation.get('outcome')} "
                     f"checks={json.dumps(evaluation.get('checks', []), ensure_ascii=False, default=str)}")
    lines.append("[result] final_reply: " + str(result.get("reply", ""))[:800])
    return "\n".join(lines), valid


def should_reflect(result: dict, evaluation: dict | None, reflection_enabled: bool,
                   budget_left: int) -> tuple[bool, str]:
    """LRN-001 价值门槛: 纯文本一问一答没有可学内容; 失败/验收未过/多步工具才值得反思。"""
    if not reflection_enabled:
        return False, "reflection_disabled"
    if budget_left <= 0:
        return False, "reflection_budget_exhausted"
    if result.get("status") in ("waiting_user", "cancelled"):
        return False, f"status={result.get('status')}"
    if not result.get("model_calls"):
        return False, "no_model_response"   # 模型一次都没应答(额度/限速/断网): 没有可反思的轨迹
    passed = bool(evaluation and evaluation.get("passed"))
    if result.get("status") != "done":
        return True, "run_not_done"
    if evaluation is not None and not passed:
        return True, "acceptance_not_passed"
    if (result.get("tool_calls") or 0) >= 2:
        return True, "multi_step_task"
    return False, "low_value_single_step"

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


import re as _re

# 用户明教识别(2026-12-30 短板③): 「记住/以后都」是用户亲手教规则,
# 不是简单任务。只认教导句式, 不认引用已有惯例(「按项目惯例校对…」
# 是用旧惯例, 不是教新惯例, 误认会把任务指令提取成垃圾记忆)。
_TAUGHT_PATTERNS = (
    _re.compile(r"(项目惯例|惯例|规则|格式|偏好|约定)\s*[:：]"),
    _re.compile(r"(以后|今后|往后|每次)(都|一律|统一)"),
    _re.compile(r"格式是"),
    _re.compile(r"(请)?(记住|记一下|别忘了|牢记|记着)"),
    _re.compile(r"convention\s*:", _re.I),
)


def is_user_taught(goal: str) -> bool:
    """目标是否含用户明教句式(记住/以后都/惯例：/格式是…)。"""
    text = goal or ""
    return any(p.search(text) for p in _TAUGHT_PATTERNS)


# 反思未触发的人话说明: 界面只显示人话, 内部 reason code 进日志/事件
REFLECTION_REASON_LABELS = {
    "no_model_response": "模型这次没有回答, 没有可总结的经验",
    "reflection_disabled": "已关掉自动总结经验",
    "reflection_budget_exhausted": "这次总结经验的次数用完了",
    "low_value_single_step": "这次任务很简单, 没有什么可学的",
    "unverified_no_reflection": "这次没有自动验证, 先不总结经验",
    "status=waiting_user": "还在等你回答, 先不总结",
    "status=cancelled": "任务已取消, 不总结",
}


def reflection_reason_label(reason: str) -> str:
    return REFLECTION_REASON_LABELS.get(reason, "这次没有总结经验")


def should_reflect(result: dict, evaluation: dict | None, reflection_enabled: bool,
                   budget_left: int, learning_mode: str = "contract",
                   goal: str = "") -> tuple[bool, str]:
    """LRN-001 价值门槛: 纯文本一问一答没有可学内容; 失败/验收未过/多步工具
    值得反思。单步成功另看证据类型: file_contains 验收确定性核实了产物
    的确切内容/格式, 用户明说的项目惯例正沉淀在这类任务里(2026-12-18
    惯例迁移种子实测: 12/12 通过但 11 个被旧门槛按步数跳过, 记忆未形成);
    只验存在(file_exists)或只验回复文本的单步成功仍跳过, 省反思调用。
    是否真有可学内容由反思器判断, 是否准入由学习合同把关。"""
    if not reflection_enabled:
        return False, "reflection_disabled"
    if budget_left <= 0:
        return False, "reflection_budget_exhausted"
    if result.get("status") in ("waiting_user", "cancelled"):
        return False, f"status={result.get('status')}"
    if not result.get("model_calls"):
        return False, "no_model_response"   # 模型一次都没应答(额度/限速/断网): 没有可反思的轨迹
    # 0.15.2: 合同模式下未验证(passed=None)不反思(review 模式候选进
    # 人工队列, 反思不浪费, 保持旧行为)。学习合同对 unverified 来源
    # 的候选全部自动拒绝, 反思只多花一次模型调用(简单任务耗时近半),
    # 还产出"学到一条不靠谱已丢掉"这种无意义展示。验收明确失败
    # (passed=False)仍反思, 错误教训可以准入。
    if (learning_mode != "review" and evaluation is not None
            and evaluation.get("passed") is None):
        return False, "unverified_no_reflection"
    passed = bool(evaluation and evaluation.get("passed"))
    # 明教不被简单任务跳过拦截(2026-12-30 短板③: 日期明教单步
    # file_exists 验收被判 low_value_single_step, 记忆没形成)。
    # 仍须确定性验收通过——合同纪律不因明教放松, unverified 上面已拦。
    if passed and result.get("status") == "done" and is_user_taught(goal):
        return True, "user_taught_rule"
    if result.get("status") != "done":
        return True, "run_not_done"
    if evaluation is not None and not passed:
        return True, "acceptance_not_passed"
    if (result.get("tool_calls") or 0) >= 2:
        return True, "multi_step_task"
    checks = (evaluation or {}).get("checks") or []
    if passed and (result.get("tool_calls") or 0) >= 1 and any(
            str(c.get("name", "")).startswith("file_contains") and c.get("passed")
            for c in checks if isinstance(c, dict)):
        return True, "verified_artifact_content"
    return False, "low_value_single_step"

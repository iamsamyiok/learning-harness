# -*- coding: utf-8 -*-
"""skill_evolution — 技能库进化(吸收批次 B, 借思想不借代码)。

- 版本化: 技能带 version / parent_id, 修复版是新版本而非原地改写;
- 分层记忆: 成功存演示(demonstration)、失败存教训(lesson),
  每条标 general(通用做法) / task_specific(特定任务);
- 失败定位: 弱技能(成功率低/回归多/强度衰减)可生成修复候选,
  候选不直接发布 —— 留出(held-out)确定性验收过门槛才保留新版,
  且仍走自动学习合同准入, 不绕过;
- 艾宾浩斯强度: retention = exp(-间隔天数 / 稳定度); 稳定度仅在
  测试/验收/benchmark 确定性通过时增强, 随时间衰减; 注入、未验证
  结果不增强(被注入 ≠ 有效), 确定性失败只小幅缩短稳定度。
演示/教训落盘前脱敏截断, 不存原始参数与密钥形态文本。
"""
from __future__ import annotations

import datetime
import math
import re

LAYERS = ("general", "task_specific")
# 能增强强度的来源: 只有确定性通过(验收/测试/benchmark/留出验证)
VERIFIED_SOURCES = {"acceptance", "test", "benchmark", "held_out"}
_MAX_TEXT = 300
_MAX_RECORDS = 20


def _now(now: datetime.datetime | None = None) -> datetime.datetime:
    return now or datetime.datetime.now(datetime.timezone.utc)


def _parse(value) -> datetime.datetime | None:
    from ..memory.temporal import parse_ts
    return parse_ts(value)


def redact(text) -> str:
    try:
        from ..memory.advanced import redact_text
        return redact_text(str(text or ""))[:_MAX_TEXT]
    except Exception:
        return str(text or "")[:_MAX_TEXT]


def sanitize_record(record: dict) -> dict:
    """演示/教训记录脱敏: 字符串递归脱敏截断, 只留可审计要点。"""
    out = {}
    for k, v in (record or {}).items():
        if isinstance(v, str):
            out[k] = redact(v)
        elif isinstance(v, list):
            out[k] = [redact(x) if isinstance(x, str) else x
                      for x in v[:20]]
        elif isinstance(v, (int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, dict):
            out[k] = sanitize_record(v)
    return out


def sanitize_records(records) -> list[dict]:
    return [sanitize_record(r) for r in (records or [])
            if isinstance(r, dict)][-_MAX_RECORDS:]


# ── 分层 ──
_SPECIFIC_HINT = re.compile(
    r"(\.(md|py|json|csv|txt|ya?ml|toml)\b|[/\\][\w.\-]+|"
    r"\b\d{4}-\d{2}-\d{2}\b|这个文件|该文件|本次|这一次)")


def classify_layer(scope: dict | None = None, text: str = "") -> str:
    """general / task_specific 确定性分层。

    绑了具体任务类型或关键词、或文本指向具体文件/日期 → task_specific;
    只绑工具/前置条件等通用做法 → general。分层决定复用面, 不决定准入。"""
    scope = scope or {}
    if scope.get("task_types") or scope.get("keywords"):
        return "task_specific"
    if _SPECIFIC_HINT.search(str(text or "")):
        return "task_specific"
    return "general"


def demonstration_record(*, goal: str = "", tool_calls: list[dict] | None = None,
                         steps: list[dict] | None = None,
                         task_type: str = "", run_id: str = "",
                         acceptance: dict | None = None,
                         layer: str | None = None) -> dict:
    """成功演示: 只记工具序列与验收方式, 不记原始参数(脱敏边界)。"""
    tools = []
    for call in tool_calls or []:
        if call.get("status") not in ("succeeded", "success", "done", None):
            continue
        tool = str(call.get("tool_name") or call.get("tool") or "").strip()
        if tool and (not tools or tools[-1] != tool):
            tools.append(tool)
    if not tools and steps:
        tools = [str(s.get("tool")) for s in steps
                 if isinstance(s, dict) and s.get("tool")]
    scope = {"task_types": [task_type]} if task_type else {}
    return sanitize_record({
        "kind": "demonstration",
        "layer": layer if layer in LAYERS else classify_layer(scope, goal),
        "goal": str(goal or "")[:160], "tools": tools,
        "task_type": task_type, "run_id": run_id,
        "acceptance": sorted((acceptance or {}).keys()),
    })


def lesson_record(*, detail: str = "", task_type: str = "", run_id: str = "",
                  layer: str | None = None, tools: list[str] | None = None) -> dict:
    """失败教训: 记失败要点(脱敏), 不断言技能是失败原因(证据边界)。"""
    scope = {"task_types": [task_type]} if task_type else {}
    return sanitize_record({
        "kind": "lesson",
        "layer": layer if layer in LAYERS else classify_layer(scope, detail),
        "detail": str(detail or "")[:_MAX_TEXT],
        "task_type": task_type, "run_id": run_id, "tools": tools or [],
        "note": "注入后验收未通过的记录, 不等于该技能导致失败",
    })


# ── 艾宾浩斯强度 ──
def initial_strength(now: datetime.datetime | None = None,
                     verified: bool = False) -> dict:
    at = _now(now).isoformat()
    return {"stability_days": 3.0, "verified_passes": 1 if verified else 0,
            "verified_failures": 0, "last_verified_at": at if verified else None,
            "last_seen_at": at}


def retention(strength: dict | None,
              now: datetime.datetime | None = None) -> float:
    """艾宾浩斯保留率 exp(-t/S): t 为距上次确定性通过(或创建)的天数。"""
    strength = strength or {}
    stability = max(0.1, float(strength.get("stability_days") or 3.0))
    anchor = _parse(strength.get("last_verified_at")
                    or strength.get("last_seen_at"))
    if anchor is None:
        return 0.5
    age_days = max(0.0, (_now(now) - anchor).total_seconds() / 86400.0)
    return round(math.exp(-age_days / stability), 4)


def update_strength(strength: dict | None, passed: bool | None,
                    source: str = "acceptance",
                    now: datetime.datetime | None = None) -> dict:
    """强度更新: 仅确定性通过增强; 未验证/注入不增强; 确定性失败小幅缩短。

    增强带间隔效应: 距上次通过越久再通过, 稳定度涨得越多(上限封顶)。"""
    out = dict(strength or initial_strength(now))
    at = _now(now)
    if passed is None or source not in VERIFIED_SOURCES:
        return out  # 无确定性证据: 不奖不惩, 只靠时间衰减
    if passed:
        anchor = _parse(out.get("last_verified_at")
                        or out.get("last_seen_at"))
        gap_days = max(0.0, (at - anchor).total_seconds() / 86400.0) \
            if anchor else 0.0
        stability = float(out.get("stability_days") or 3.0)
        factor = 1.6 + min(1.4, gap_days / max(stability, 1.0))
        out["stability_days"] = round(min(365.0, stability * factor), 3)
        out["verified_passes"] = int(out.get("verified_passes") or 0) + 1
        out["last_verified_at"] = at.isoformat()
    else:
        stability = float(out.get("stability_days") or 3.0)
        out["stability_days"] = round(max(0.5, stability * 0.8), 3)
        out["verified_failures"] = int(out.get("verified_failures") or 0) + 1
    out["last_seen_at"] = at.isoformat()
    return out


# ── 弱技能定位与修复候选 ──
def is_skill(item: dict) -> bool:
    skill = (item.get("content") or {}).get("skill") or {}
    return item.get("item_type") == "skill" or bool(skill.get("steps"))


def skill_meta(item: dict) -> dict:
    content = item.get("content") or {}
    skill = content.get("skill") or {}
    version = skill.get("version") or content.get("skill_version") or 1
    try:
        version = max(1, int(version))
    except (TypeError, ValueError):
        version = 1
    layer = skill.get("layer") or content.get("layer")
    if layer not in LAYERS:
        layer = classify_layer(item.get("scope") or {},
                               f"{item.get('title', '')} {content.get('content', '')}")
    return {"version": version,
            "parent_id": skill.get("parent_id")
            or content.get("skill_parent_id") or "",
            "layer": layer, "steps": skill.get("steps") or []}


def weak_reasons(item: dict,
                 now: datetime.datetime | None = None) -> list[str]:
    """弱技能判定(确定性统计): 回归占优 / 成功率低 / 强度衰减且久未验证。"""
    if not is_skill(item):
        return []
    verified = int(item.get("verified_outcomes") or 0)
    regressions = int(item.get("regression_count") or 0)
    usage = int(item.get("usage_count") or 0)
    reasons = []
    if regressions >= 2 and regressions > verified:
        reasons.append(f"回归 {regressions} 次多于已验证成功 {verified} 次")
    total = verified + regressions
    if total >= 3 and verified / total < 0.5:
        reasons.append(f"注入后成功率 {verified}/{total} 低于一半")
    strength = item.get("strength") or (item.get("content") or {}).get("strength")
    if usage >= 3 and strength and retention(strength, now) < 0.2:
        reasons.append("强度已衰减到 0.2 以下且久未确定性通过")
    return reasons


def repair_candidate(item: dict, lessons: list[dict] | None = None,
                     evidence_refs: list[str] | None = None) -> dict | None:
    """弱技能 → 修复候选(version+1, parent=旧技能)。

    只生成候选, 不发布: 调用方必须先过留出验证(held_out_gate),
    再经合同准入; 步骤不发明新工具, 教训以约束形式并入内容。"""
    meta = skill_meta(item)
    if not meta["steps"]:
        return None
    lesson_texts = [str(r.get("detail") or "") for r in sanitize_records(lessons)
                    if r.get("detail")][-_MAX_RECORDS:]
    content = str((item.get("content") or {}).get("content") or "")
    if lesson_texts:
        content += " 修复要点(来自失败教训): " + "; ".join(lesson_texts[:5])
    title = str(item.get("title") or "技能")[:160]
    return {
        "type": "skill",
        "title": f"{title}(修复版 v{meta['version'] + 1})"[:200],
        "content": content,
        "scope": dict(item.get("scope") or {}),
        "steps": [dict(s) for s in meta["steps"]],
        "evidence_refs": list(evidence_refs or []),
        "evidence_level": "E1",
        "counterexamples": ["修复版须经留出确定性验收, 未过门槛不保留",
                            "工具或工作区状态不同时步骤可能不适用"],
        "skill_version": meta["version"] + 1,
        "skill_parent_id": item.get("id") or "",
        "layer": meta["layer"],
        "lessons": sanitize_records(lessons),
        "held_out_required": True,
        "weak_reasons": weak_reasons(item),
    }


def held_out_gate(item: dict, results: list[dict] | None,
                  min_samples: int = 3, min_rate: float = 0.8) -> dict:
    """留出验证门槛: 样本够、全部有确定性结论、通过率达标且不劣于父版。

    results: [{passed: True|False|None, run_id}]。任一 unverified 样本
    使整批不可判(fail-closed), 不挑样本凑通过率。"""
    results = list(results or [])
    verified = int(item.get("verified_outcomes") or 0)
    regressions = int(item.get("regression_count") or 0)
    parent_rate = (verified / (verified + regressions)
                   if (verified + regressions) else None)
    if len(results) < min_samples:
        return {"kept": False, "reason": f"留出样本不足({len(results)}/{min_samples})",
                "samples": len(results), "parent_rate": parent_rate}
    if any(r.get("passed") is None for r in results):
        return {"kept": False, "reason": "留出样本含未验证结论, 不可判",
                "samples": len(results), "parent_rate": parent_rate}
    passed_n = sum(1 for r in results if r.get("passed") is True)
    rate = passed_n / len(results)
    threshold = max(min_rate, parent_rate or 0.0)
    kept = rate >= threshold
    return {"kept": kept,
            "reason": (f"留出通过率 {passed_n}/{len(results)} 达到门槛"
                       if kept else
                       f"留出通过率 {passed_n}/{len(results)} 未达门槛"
                       f"(需 >= {threshold:.2f}), 不保留新版"),
            "samples": len(results), "passed": passed_n,
            "rate": round(rate, 3), "parent_rate": parent_rate,
            "threshold": round(threshold, 3)}


def evolution_report(memories: list[dict],
                     records: list[dict] | None = None,
                     now: datetime.datetime | None = None) -> dict:
    """技能库进化视图: 版本谱系/分层/演示教训计数/强度/弱技能。"""
    by_item: dict[str, list[dict]] = {}
    for r in records or []:
        by_item.setdefault(str(r.get("memory_item_id") or ""), []).append(r)
    skills, weak = [], []
    for m in memories or []:
        if not is_skill(m):
            continue
        meta = skill_meta(m)
        recs = by_item.get(str(m.get("id")), [])
        demos = [r for r in recs if r.get("kind") == "demonstration"]
        lessons = [r for r in recs if r.get("kind") == "lesson"]
        strength = m.get("strength") or (m.get("content") or {}).get("strength") or {}
        reasons = weak_reasons(m, now)
        row = {
            "id": m.get("id"), "title": m.get("title"), "status": m.get("status"),
            "version": meta["version"], "parent_id": meta["parent_id"],
            "layer": meta["layer"],
            "valid_from": m.get("valid_from"), "valid_until": m.get("valid_until"),
            "superseded_by": m.get("superseded_by"),
            "demonstrations": len(demos), "lessons": len(lessons),
            "demonstrations_by_layer": {
                layer: sum(1 for r in demos
                           if (r.get("payload") or r).get("layer") == layer)
                for layer in LAYERS},
            "lessons_by_layer": {
                layer: sum(1 for r in lessons
                           if (r.get("payload") or r).get("layer") == layer)
                for layer in LAYERS},
            "strength": strength,
            "retention": retention(strength, now) if strength else None,
            "weak_reasons": reasons,
            "repair_available": bool(reasons),
        }
        skills.append(row)
        if reasons:
            weak.append(row["id"])
    return {"skills": skills, "weak_skill_ids": weak,
            "note": "强度仅确定性通过才增强; 修复版须留出验证+合同准入才保留"}

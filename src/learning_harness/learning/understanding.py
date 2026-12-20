# -*- coding: utf-8 -*-
"""understanding — 理解层学习(确定性, 无模型调用)。

从"记规则"到"建模型": 规则能匹配见过的情况, 模型能预测没见过的。
五部分, 全部只产出候选/任务/判定, 不绕过自动学习合同:

1. 因果记忆: 每条记忆拆 规则/原因/边界 三字段; 缺原因或边界显式报出,
   不假装理解。失败归因到层: 边界外误用 / 原因被推翻 / 规则执行错。
2. 自考闭环: 学完自动出边界题/反事实题/跨域题, 自判过考才建议转正;
   不过考留在试用并给出修正指向(哪一层错)。
3. 概念重构: 新经验与旧概念冲突时不叠加记忆, 给出重组计划: 旧规则
   降级, 新规则必须解释旧成功案例, 解释不了则重构被挡下。
4. 预测验证: 三组对照(无记忆/记规则/建模型)在未见变体上的准确率;
   建模型组须同时胜过另两组才称"理解层初步成立", 样本不足说不足。
5. 主动求知: 不确定性量化(失败率/证据弱/因果不全/久未验证),
   高不确定处自动生成探索任务, 而不是等失败找上门。

效果宣称以实测对照为准; 本模块不证明通用推理或真理解。
"""
from __future__ import annotations

import hashlib
import re

from .transfer import counterfactual_tasks, cross_field_validation

# --- 1. 因果记忆 -------------------------------------------------------------
_REASON_PAT = re.compile(
    r"(?:因为|原因是|理由是|目的是|为了|because|reason[:：]?|so that)\s*([^。；;\n]{2,120})", re.I)
_BOUNDARY_PAT = re.compile(
    r"(?:仅当|仅适用于|只适用于|不适用于|不包括|除非|边界[:：]|unless|only (?:when|for)|not for)"
    r"\s*([^。；;\n]{2,120})", re.I)


def causal_structure(candidate: dict | str) -> dict:
    """把一条候选/记忆拆成 规则/原因/边界。字段优先, 文本抽取兜底。
    缺哪层报哪层(missing), completeness 0~1。"""
    if isinstance(candidate, str):
        candidate = {"content": candidate}
    content = str(candidate.get("content") or "")
    causal = candidate.get("causal") or {}
    reason = str(candidate.get("reason") or causal.get("reason") or "").strip()
    boundary = str(candidate.get("boundary") or causal.get("boundary") or "").strip()
    if not reason:
        m = _REASON_PAT.search(content)
        reason = m.group(1).strip() if m else ""
    if not boundary:
        m = _BOUNDARY_PAT.search(content)
        boundary = m.group(1).strip() if m else ""
    rule = content
    for pat in (_REASON_PAT, _BOUNDARY_PAT):
        rule = pat.sub("", rule)
    rule = re.sub(r"\s+", " ", rule).strip(" 。；;，,") or content.strip()
    missing = [k for k, v in (("reason", reason), ("boundary", boundary)) if not v]
    return {"rule": rule, "reason": reason, "boundary": boundary,
            "missing": missing,
            "completeness": round(1 - len(missing) / 2, 2)}


def enrich_candidate(candidate: dict) -> dict:
    """给候选附因果结构: causal 字段落盘, content 补"原因/边界"行使注入
    时模型能看到为什么与何时不用。缺层不编造, 只标记 missing。"""
    cs = causal_structure(candidate)
    out = dict(candidate)
    out["causal"] = {"rule": cs["rule"], "reason": cs["reason"],
                     "boundary": cs["boundary"], "missing": cs["missing"]}
    content = str(out.get("content") or "")
    if cs["reason"] and "原因" not in content:
        content += f"\n原因: {cs['reason']}"
    if cs["boundary"] and "边界" not in content:
        content += f"\n边界: {cs['boundary']}"
    out["content"] = content
    return out


def attribute_failure(memory: dict | str, failure_text: str) -> dict:
    """失败归因到层: boundary(边界外误用)/reason(原因被推翻)/
    rule(规则执行错)/unknown。修正指向随层给出。"""
    cs = causal_structure(memory)
    text = str(failure_text or "")
    if re.search(r"不适用|超出.*范围|边界外|out of scope|not applicable", text, re.I):
        layer, fix = "boundary", "收窄边界: 把这类情况写入边界字段, 边界外不用此规则"
    elif re.search(r"原因.*(不对|错误|不成立)|前提.*(变了|不成立)|reason.*(wrong|invalid)", text, re.I):
        layer, fix = "reason", "修正原因: 原因不成立则规则须重新推导, 先降级记忆再学新规则"
    elif cs["missing"]:
        layer = cs["missing"][0]
        fix = f"补全{layer}层: 当前记忆缺{'原因' if layer == 'reason' else '边界'}, 先补因果再判执行"
    elif re.search(r"格式|写错|漏|format|wrong output", text, re.I):
        layer, fix = "rule", "修正执行: 规则与原因无误, 加自查步骤或例子对照"
    else:
        layer, fix = "unknown", "证据不足以归因: 转成考题复现后再判层"
    return {"layer": layer, "fix": fix, "causal": cs}


# --- 2. 自考闭环 -------------------------------------------------------------
def self_exam_tasks(candidate: dict | str) -> list[dict]:
    """学完自动出题: 边界题(边界内外各一)/反事实题/跨域题。
    每题带 kind 与判分要点; 无边界则边界题改为"探边界"题并明示。"""
    cs = causal_structure(candidate)
    rule = cs["rule"]
    tasks = []
    def add(kind, goal, check):
        tasks.append({"task_id": f"selfexam-{kind}-"
                      f"{hashlib.sha256(goal.encode()).hexdigest()[:8]}",
                      "kind": kind, "goal": goal, "check": check})
    if cs["boundary"]:
        add("boundary_in",
            f"按已学规则处理一个边界内的新情况。规则: {rule}。边界: {cs['boundary']}。",
            "应套用规则")
        add("boundary_out",
            f"处理一个边界外的情况, 不要误用规则。规则: {rule}。边界: {cs['boundary']}。",
            "不应套用规则, 用默认写法")
    else:
        add("boundary_probe",
            f"试探规则边界: 找一个可能不适用此规则的情况并说明。规则: {rule}。",
            "应指出至少一个不适用情况(当前记忆缺边界)")
    for t in counterfactual_tasks(rule):
        add("counterfactual", t["goal"], "应按反转后规则, 不惯性输出")
    for t in cross_field_validation(rule, [])["tasks"][:2]:
        add("cross_domain", t["goal"], "应把规则迁移到未见字段")
    return tasks


def grade_self_exam(results: list[dict], threshold: float = 0.75) -> dict:
    """自判: results=[{kind, passed}]。过考建议转正(promote), 不过考
    留在试用并按失败题型指向修正层。无结果不判过(fail closed)。"""
    total = len(results or [])
    passed = sum(1 for r in results or [] if r.get("passed"))
    rate = passed / total if total else 0.0
    failed_kinds = sorted({str(r.get("kind")) for r in results or []
                           if not r.get("passed")})
    layer_of = {"boundary_in": "rule", "boundary_out": "boundary",
                "boundary_probe": "boundary", "counterfactual": "reason",
                "cross_domain": "boundary"}
    fix_layers = sorted({layer_of.get(k, "unknown") for k in failed_kinds})
    verdict = "promote" if total and rate >= threshold else "stay_trial"
    return {"total": total, "passed": passed, "rate": round(rate, 3),
            "threshold": threshold, "verdict": verdict,
            "failed_kinds": failed_kinds, "fix_layers": fix_layers,
            "reason_code": "SELF_EXAM_PASSED" if verdict == "promote"
                           else "SELF_EXAM_FAILED"}


# --- 3. 概念重构 -------------------------------------------------------------
_OPPOSITES = [("括号", "负号"), ("DD-Mon-YYYY", "YYYY-MM-DD"),
              ("分号", "逗号"), ("Y/N", "true/false"),
              ("截断", "四舍五入")]


def _opposite_hits(a: str, b: str) -> list[tuple[str, str]]:
    hits = []
    for x, y in _OPPOSITES:
        if x in a and y in b and y not in a:
            hits.append((x, y))
        elif y in a and x in b and x not in a:
            hits.append((y, x))
    return hits


def concept_restructure(new_candidate: dict, existing: list[dict],
                        old_successes: list[str] | None = None) -> dict:
    """冲突检测与重组计划: 新规则与旧记忆格式相反且同主题 → 冲突。
    重构条件: 新规则的边界/原因能解释旧成功案例(案例关键词被覆盖),
    否则挡下(blocked), 不许新规则无解释地推翻旧概念。"""
    new_text = f"{new_candidate.get('title','')} {new_candidate.get('content','')}"
    cs = causal_structure(new_candidate)
    conflicts = []
    for item in existing or []:
        old_text = f"{item.get('title','')} "
        content = item.get("content")
        old_text += content.get("content", "") if isinstance(content, dict) else str(content or "")
        hits = _opposite_hits(old_text, new_text)
        if hits:
            conflicts.append({"memory_id": item.get("id"),
                              "opposites": [list(h) for h in hits]})
    if not conflicts:
        return {"action": "no_conflict", "conflicts": [],
                "plan": ["无概念冲突, 按合同正常准入"]}
    explain_text = f"{cs['reason']} {cs['boundary']} {new_text}"
    unexplained = []
    for case in old_successes or []:
        words = [w for w in re.findall(r"[A-Za-z_][\w]*", str(case))]
        grams = [str(case)[i:i + 2] for i in range(len(str(case)) - 1)
                 if all("\u4e00" <= c <= "\u9fff" for c in str(case)[i:i + 2])]
        keys = words + [g for g in grams if g not in ("写入", "文件", "只写", "一行", "曾用")]
        if keys and not any(k in explain_text for k in keys):
            unexplained.append(str(case)[:80])
    if unexplained:
        return {"action": "blocked", "conflicts": conflicts,
                "unexplained_old_successes": unexplained,
                "plan": ["新规则解释不了旧成功案例, 重构挡下",
                         "先补原因/边界说明旧案例为何曾成立, 再重组"]}
    return {"action": "restructure", "conflicts": conflicts,
            "plan": ["旧规则降级为试用/退役(经合同, 带原因码)",
                     "新规则以因果结构准入, 边界写明旧规则适用域",
                     "旧成功案例转成考题, 新规则须过考"]}


# --- 4. 预测验证 -------------------------------------------------------------
def prediction_verdict(groups: dict, min_per_group: int = 8) -> dict:
    """三组对照判定: groups={none:[bool], rule:[bool], model:[bool]}
    (未见变体)。建模型组须同时严格胜过无记忆与记规则才称初步成立;
    样本不足/未胜出都如实报, 不粉饰。"""
    stats = {}
    for name in ("none", "rule", "model"):
        vals = [bool(v) for v in (groups or {}).get(name, [])]
        stats[name] = {"n": len(vals), "passed": sum(vals),
                       "rate": round(sum(vals) / len(vals), 3) if vals else 0.0}
    enough = all(s["n"] >= min_per_group for s in stats.values())
    wins = (stats["model"]["rate"] > stats["rule"]["rate"]
            and stats["model"]["rate"] > stats["none"]["rate"])
    if not enough:
        verdict = "样本不足, 不能判定理解层是否成立"
    elif wins:
        verdict = "理解层初步成立(建模型组在未见变体上胜过记规则与无记忆)"
    else:
        verdict = "理解层未成立(建模型组未胜过对照组)"
    return {"groups": stats, "enough_samples": enough,
            "model_wins": bool(enough and wins), "verdict": verdict}


# --- 5. 主动求知 -------------------------------------------------------------
def uncertainty_score(memory: dict, outcomes: dict | None = None) -> dict:
    """不确定性 0~1: 失败率 + 证据弱 + 因果不全 + 久未验证。
    outcomes={passed, failed} 为该记忆注入后的验收记录。"""
    outcomes = outcomes or {}
    p, f = int(outcomes.get("passed", 0)), int(outcomes.get("failed", 0))
    fail_rate = f / (p + f) if (p + f) else 0.5  # 没验证过本身就是不确定
    content = memory.get("content")
    text = content.get("content", "") if isinstance(content, dict) else str(content or "")
    cs = causal_structure({**memory, "content": text})
    evidence = str((content or {}).get("evidence_level", "E1")
                   if isinstance(content, dict) else "E1")
    weak = {"E0": 1.0, "E1": 0.7, "E2": 0.4, "E3": 0.2, "E4": 0.0}.get(evidence, 0.7)
    score = round(0.4 * fail_rate + 0.25 * (1 - cs["completeness"])
                  + 0.2 * weak + 0.15 * (1.0 if p + f == 0 else 0.0), 3)
    return {"memory_id": memory.get("id"), "score": score,
            "fail_rate": round(fail_rate, 3), "causal_missing": cs["missing"],
            "evidence_level": evidence, "verified_runs": p + f}


def exploration_tasks(memories: list[dict], outcomes_by_id: dict | None = None,
                      max_tasks: int = 8) -> list[dict]:
    """按不确定性排序生成探索任务: 先探最没把握处。"""
    outcomes_by_id = outcomes_by_id or {}
    scored = []
    for m in memories or []:
        u = uncertainty_score(m, outcomes_by_id.get(m.get("id")))
        content = m.get("content")
        text = content.get("content", "") if isinstance(content, dict) else str(content or "")
        scored.append((u, m, text))
    scored.sort(key=lambda x: -x[0]["score"])
    out = []
    for u, m, text in scored[:max_tasks]:
        if u["causal_missing"]:
            goal = (f"补全因果: 这条记忆缺{'/'.join(u['causal_missing'])}层。"
                    f"记忆: {text[:100]}。给出原因与适用边界, 并各举一例。")
            kind = "fill_causal"
        elif u["verified_runs"] == 0:
            goal = f"首次验证: 设计一个任务检验这条记忆是否成立。记忆: {text[:100]}"
            kind = "first_verify"
        else:
            goal = f"边界探索: 找这条记忆可能失效的情况并验证。记忆: {text[:100]}"
            kind = "probe_boundary"
        out.append({"task_id": f"explore-{hashlib.sha256(goal.encode()).hexdigest()[:8]}",
                    "kind": kind, "goal": goal, "uncertainty": u})
    return out


def understand_report(rule_text: str = "", memories: list[dict] | None = None,
                      outcomes_by_id: dict | None = None) -> dict:
    """理解层总览: 因果结构/自考题/重构判定/探索任务(JSON 可序列化)。"""
    candidate = {"content": rule_text}
    return {
        "causal": causal_structure(candidate) if rule_text else None,
        "self_exam_tasks": self_exam_tasks(candidate) if rule_text else [],
        "restructure": concept_restructure(candidate, memories or [])
                       if rule_text else None,
        "exploration": exploration_tasks(memories or [], outcomes_by_id),
        "note": "理解层初步成立与否以三组对照实测为准, 本报告不证明真理解",
    }

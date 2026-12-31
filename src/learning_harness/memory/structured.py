# -*- coding: utf-8 -*-
"""structured — 结构化 scope / Beta 后验 / 选择性注入 / 双通道 / 关系边。

2026-12-30 深度研究建议 1/2/4/5/6/7 的本地实现:
1. scope 结构化拆分: {谓词, 动作, 预期效果, 失效条件, 改写集},
   自然语言 scope 只作展示, 适用判定走结构字段, 抗措辞改写。
2. 注入效用后验: helpful/harmful 计数 → Beta 后验均值与下界,
   晋升需下界过阈且样本足够, 淘汰由后验触发(不靠年龄/LLM 自评)。
4. 选择性注入与弃权: 判别门低相关弃权, 条数+token 双预算。
5. 双通道: 策略条目与案例条目分开分类/计效用, 分阶段注入。
6. 失败蒸馏: 只以「失效条件+避免动作」进试用, 禁原始轨迹注入。
7. 治理关系边: supersedes/conflicts/requires/applies_with 四类,
   检索时冲突裁决与失效过滤, 不做实体知识图谱。
"""
from __future__ import annotations

import math
import re

# 同义概念组: 改写集与谓词匹配共用。只收已验证任务族的主题词,
# 泛词(文件/任务)不入组, 防全域误注入。
SYNONYM_GROUPS: dict[str, tuple[str, ...]] = {
    "ratio": ("百分比", "占比", "比例", "通过率", "百分率", "percent", "ratio"),
    "money": ("金额", "千分位", "货币", "人民币", "thousand", "money"),
    "date": ("日期", "年月日", "date", "deadline", "截止"),
    "code": ("代码", "函数", "python", "function", "code", "编程"),
    "summary": ("摘要", "总结", "概括", "提炼", "归纳", "summary"),
    "backup": ("备份", "backup", ".bak"),
    "csv": ("csv", "分隔符", "分号", "delimiter", "semicolon"),
    "boolean": ("布尔", "boolean", "是/否", "true/false"),
    "duration": ("时长", "duration", "小时", "分钟"),
    "phone": ("手机号", "电话", "脱敏", "phone"),
    "report": ("周报", "报告", "weekly report"),
    "naming": ("命名", "文件名", "naming", "filename"),
}

_NEGATION = ("不要", "不用", "无需", "禁止", "do not", "don't", "never", "without")
_READONLY = ("读取", "查看", "解释", "说明", "运行", "read", "explain", "run")


def _text_of(item: dict) -> str:
    return f"{item.get('title', '')} {(item.get('content') or {}).get('content', '')}"


def concepts_of(text: str) -> set[str]:
    low = (text or "").lower()
    return {name for name, words in SYNONYM_GROUPS.items()
            if any(w in low for w in words)}


def derive_structured_scope(item: dict) -> dict:
    """从已有 scope/内容派生结构化 scope(旧记忆无需迁移)。

    已存 scope.structured 时以存量为准(合同发布时写入), 否则现派生。
    """
    scope = item.get("scope") or {}
    stored = scope.get("structured")
    if isinstance(stored, dict) and stored.get("predicates"):
        return stored
    text = _text_of(item)
    keywords = [str(k) for k in (scope.get("keywords") or [])]
    preconditions = [str(k) for k in (scope.get("preconditions") or [])]
    concepts = sorted(concepts_of(text + " " + " ".join(keywords + preconditions)))
    rewrites: list[str] = []
    for concept in concepts:
        for word in SYNONYM_GROUPS[concept]:
            if word not in rewrites:
                rewrites.append(word)
    invalid = [f"goal_negates:{w}" for w in keywords[:4]]
    if "code" in concepts:
        invalid.append("readonly_goal")
        invalid.append("language_mismatch")
    return {
        "predicates": {
            "task_types": [str(t) for t in (scope.get("task_types") or [])],
            "tools": [str(t) for t in (scope.get("tools") or [])],
            "keywords": keywords,
            "preconditions": preconditions,
            "concepts": concepts,
        },
        "action": str((item.get("content") or {}).get("content", ""))[:200],
        "expected_effect": str(item.get("title", ""))[:120],
        "invalid_conditions": invalid,
        "rewrites": rewrites[:24],
    }


def structured_for_candidate(raw: dict, scope: dict) -> dict:
    """合同发布时把候选拆成结构化 scope 存入 scope.structured。"""
    item = {"title": raw.get("title", ""),
            "content": {"content": raw.get("content", "")},
            "scope": scope}
    return derive_structured_scope(item)


def invalid_condition_hit(item: dict, goal_text: str) -> str | None:
    """失效条件命中 → 不注入原因码; 无命中返回 None。

    只认结构化失效条件里可判定的两类: 目标否定主题词、只读目标
    对代码惯例。语言冲突由 retriever.code_style_applies 既有逻辑管。
    """
    structured = derive_structured_scope(item)
    goal = (goal_text or "").lower().replace("*", "")
    keywords = structured["predicates"]["keywords"]
    for marker in _NEGATION:
        i = goal.find(marker)
        if i == -1:
            continue
        window = goal[i + len(marker): i + len(marker) + 24]
        if any(k.lower() in window for k in keywords if len(k) >= 2):
            return "structured_invalid_negation"
        if concepts_of(window) & set(structured["predicates"]["concepts"]):
            return "structured_invalid_negation"
    if "readonly_goal" in structured["invalid_conditions"]:
        stripped = goal.strip()
        if any(stripped.startswith(w) for w in _READONLY) and not re.search(
                r"(修改|编辑|重写|修复|实现|新建|创建|写入|edit|write|implement)",
                goal):
            return "structured_invalid_readonly"
    return None


def predicate_match(item: dict, goal_text: str,
                    task_type: str | None = None) -> float:
    """结构谓词与目标的匹配分 0~1: 概念同组(改写抗性)为主信号。

    关键词字面命中 0.5, 概念同组命中 0.6, task_type 命中 +0.2,
    工具命中 +0.2, 上限 1。无谓词返回 0(不靠结构救回)。
    """
    structured = derive_structured_scope(item)
    pred = structured["predicates"]
    goal = (goal_text or "").lower()
    score = 0.0
    if any(k.lower() in goal for k in pred["keywords"] if len(k) >= 2):
        score = max(score, 0.5)
    # csv/code 是容器/泛概念: 任何 CSV 任务都共享, 作谓词会误注入
    # (2026-12-30 全量回归: 金额任务误注入日期惯例)。只认主题概念。
    theme = set(pred["concepts"]) - {"csv", "code"}
    if concepts_of(goal_text) & theme:
        score = max(score, 0.6)
    if task_type and task_type in pred["task_types"]:
        score += 0.2
    if any(t.lower() in goal for t in pred["tools"]):
        score += 0.2
    return round(min(1.0, score), 3)


# ── 2. Beta 后验 ────────────────────────────────────────────────────

def _beta_lower(alpha: float, beta: float, z: float = 1.645) -> float:
    """Beta 后验下界(正态近似, 5% 分位); 小样本时保守。"""
    mean = alpha / (alpha + beta)
    var = alpha * beta / ((alpha + beta) ** 2 * (alpha + beta + 1))
    return max(0.0, mean - z * math.sqrt(var))


def beta_posterior(helpful: int, harmful: int) -> dict:
    """helpful/harmful → Beta(1+h, 1+m) 后验均值/下界/样本量。"""
    helpful, harmful = max(0, int(helpful)), max(0, int(harmful))
    alpha, beta = 1.0 + helpful, 1.0 + harmful
    return {"helpful": helpful, "harmful": harmful,
            "samples": helpful + harmful,
            "mean": round(alpha / (alpha + beta), 4),
            "lower": round(_beta_lower(alpha, beta), 4)}


def posterior_decision(item: dict, *, promote_lower: float = 0.40,
                       min_samples: int = 3,
                       retire_upper_mean: float = 0.35) -> dict:
    """后验处置: promote(下界过阈+样本足)/retire(均值过低+有回归)/hold。

    阈值校准: 3 成功 0 回归 Beta(4,1) 下界≈0.47 过 0.40;
    3 成功 1 回归 Beta(4,2) 下界≈0.30 不过 → hold 继续试用,
    不误晋升也不误淘汰。退役需均值<0.35 且样本>=4, 防小样本误杀。
    """
    helpful = int(item.get("verified_outcomes") or 0)
    harmful = int(item.get("regression_count") or 0)
    post = beta_posterior(helpful, harmful)
    if post["samples"] >= min_samples and post["lower"] >= promote_lower:
        action = "promote"
    elif post["samples"] >= 4 and post["mean"] < retire_upper_mean \
            and harmful > helpful:
        action = "retire"
    else:
        action = "hold"
    return {**post, "action": action,
            "reason_code": f"POSTERIOR_{action.upper()}"}


# ── 4. 选择性注入与弃权 ─────────────────────────────────────────────

def selective_gate(relevance: float, *, min_relevance: float = 0.45,
                   abstain_floor: float = 0.30,
                   action_applies: bool = False,
                   analogy: float = 0.0) -> dict:
    """判别门: 过阈注入; 阈下但有动作适用/类比救回; 地板下弃权。

    旧逻辑「最高分一条即使低于阈值也保留」在无相关记忆时会误注入
    地板记忆; 地板 0.30 下一律弃权(负例集弃权正确率的来源)。
    """
    if relevance >= min_relevance:
        return {"inject": True, "reason": "gate_pass"}
    if action_applies or analogy >= 0.6:
        return {"inject": relevance >= abstain_floor,
                "reason": "gate_rescue" if relevance >= abstain_floor
                else "gate_abstain"}
    return {"inject": False, "reason": "gate_abstain"}


def dual_budget_ok(used_chars: int, block_chars: int, *,
                   budget_chars: int, budget_tokens: int | None = None) -> bool:
    """条数外双预算: 字符预算 + token 近似预算(中文约 1.5 字/token)。"""
    if used_chars + block_chars > budget_chars:
        return False
    if budget_tokens is not None:
        if (used_chars + block_chars) / 1.5 > budget_tokens:
            return False
    return True


# ── 5. 双通道 ───────────────────────────────────────────────────────

def channel_of(item: dict) -> str:
    """策略通道(抽象规则) vs 案例通道(具体成败案例/避坑)。"""
    content = item.get("content") or {}
    if content.get("channel") in ("strategy", "case"):
        return content["channel"]
    from .typing import canonical_type
    if canonical_type(item=item) == "error_lesson":
        return "case"
    if content.get("case") or content.get("example"):
        return "case"
    return "strategy"


def channel_order(items: list[dict], phase: str = "start") -> list[dict]:
    """分阶段排序: start 策略优先(案例至多垫后), retry 案例优先。

    保持组内原排序(相关性), 只调通道间次序。
    """
    strategy = [i for i in items if channel_of(i) == "strategy"]
    case = [i for i in items if channel_of(i) == "case"]
    return case + strategy if phase == "retry" else strategy + case


# ── 6. 失败经验蒸馏 ─────────────────────────────────────────────────

def distill_failure_lesson(*, title: str, failure: str, avoid: str,
                           invalid_condition: str,
                           scope: dict | None = None) -> dict:
    """失败轨迹 → 试用候选: 只含失效条件+避免动作, 不含原始轨迹。

    返回合同候选 raw dict(type=error_lesson), 仍须过合同准入;
    原始失败细节只留一句摘要, 防错误归因整段注入污染。
    """
    failure = " ".join(str(failure or "").split())[:160]
    return {
        "type": "error_lesson",
        "title": str(title or "避坑规则")[:80],
        "content": (f"失效条件: {invalid_condition}。避免动作: {avoid}。"
                    f"失败摘要: {failure}"),
        "scope": scope or {},
        "channel": "case",
    }


# ── 7. 治理关系边 ───────────────────────────────────────────────────

RELATION_KINDS = ("supersedes", "conflicts", "requires", "applies_with")


def relation_edges(item: dict) -> dict[str, list[str]]:
    """条目关系边: content.relations 或 scope 同名字段, 只认四类。"""
    content = item.get("content") or {}
    scope = item.get("scope") or {}
    stored = content.get("relations") or scope.get("relations") or {}
    edges: dict[str, list[str]] = {}
    for kind in RELATION_KINDS:
        values = stored.get(kind) or content.get(kind) or scope.get(kind) or []
        if isinstance(values, str):
            values = [values]
        edges[kind] = [str(v) for v in values if str(v).strip()]
    return edges


def resolve_relations(candidates: list[dict]) -> tuple[list[dict], list[dict]]:
    """冲突裁决+依赖过滤: 返回 (保留, 跳过[{id, reason}])。

    conflicts 对中保留后验/证据更强者; requires 指向不在候选集的
    条目跳过(依赖未满足不注入半套规则); supersedes 指向的旧条目
    若仍在候选集则跳过旧者。
    """
    by_id = {c["id"]: c for c in candidates}
    skip: dict[str, str] = {}
    for cand in candidates:
        edges = relation_edges(cand)
        for old_id in edges["supersedes"]:
            if old_id in by_id and old_id != cand["id"]:
                skip.setdefault(old_id, "relation_superseded")
        for other_id in edges["conflicts"]:
            other = by_id.get(other_id)
            if other is None or other_id == cand["id"]:
                continue
            mine = posterior_decision(cand)["lower"]
            theirs = posterior_decision(other)["lower"]
            loser = other_id if mine >= theirs else cand["id"]
            skip.setdefault(loser, "relation_conflict_loser")
        for req_id in edges["requires"]:
            if req_id not in by_id:
                skip[cand["id"]] = "relation_requires_missing"
    kept = [c for c in candidates if c["id"] not in skip]
    skipped = [{"id": i, "reason": r} for i, r in skip.items()]
    return kept, skipped

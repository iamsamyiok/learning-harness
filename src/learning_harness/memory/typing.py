# -*- coding: utf-8 -*-
"""typing — 记忆分型(M3): 事实/惯例/流程/错误教训/偏好。

五类记忆的准入、衰减、试用与注入优先级独立配置, 不再共用一套参数:
- fact 事实: 需验收通过; 衰减慢(半衰期 365d); 注入优先级中。
- convention 惯例: 需验收通过, 或用户显式确认导入的团队惯例库
  (outcome=user_confirmed, 仍进 E1 试用); 半衰期 180d; 优先级高。
- procedure 流程(含技能): 需验收通过; 半衰期 180d; 优先级高。
- error_lesson 错误教训: 可来自验收失败的运行(错误学习); 弱注入
  (低优先级、摘要截断、标注未验证), 经已验证成功转正为普通记忆;
  半衰期 90d(避坑规则过期快)。
- preference 偏好: 验收通过或用户确认(outcome=user_confirmed); 半衰期 365d。

旧类型映射兼容: rule/constraint/heuristic→convention,
failure_pattern→error_lesson, skill→procedure, fact/preference 不变。
旧记忆无 content.memory_type 时按 item_type 映射推导, 不需数据迁移。
"""
from __future__ import annotations

import datetime
import math

CANONICAL_TYPES = ("fact", "convention", "procedure", "error_lesson", "preference")

LEGACY_TYPE_MAP = {
    "rule": "convention",
    "constraint": "convention",
    "heuristic": "convention",
    "failure_pattern": "error_lesson",
    "skill": "procedure",
    "fact": "fact",
    "preference": "preference",
    "convention": "convention",
    "procedure": "procedure",
    "error_lesson": "error_lesson",
}

# 每类独立策略。trial_* 为相对合同全局默认的覆盖(None=用全局);
# promote_verified 为转正/晋级所需已验证成功(或独立支持)次数。
TYPE_POLICY: dict[str, dict] = {
    "fact": {
        "label_zh": "事实", "label_en": "fact",
        "allow_failed_run": False, "allow_user_confirmed": False,
        "weak_injection": False, "injection_priority": 0.02,
        "decay_half_life_days": 365.0,
        "trial_max_injections": None, "trial_ttl_days": None,
        "promote_verified": None,
    },
    "convention": {
        "label_zh": "惯例", "label_en": "convention",
        # 团队惯例库导入是用户显式确认动作(CLI conventions import --confirm);
        # 反思器路径从不设置 outcome=user_confirmed, 不构成绕过
        "allow_failed_run": False, "allow_user_confirmed": True,
        "weak_injection": False, "injection_priority": 0.05,
        "decay_half_life_days": 180.0,
        "trial_max_injections": None, "trial_ttl_days": None,
        "promote_verified": None,
    },
    "procedure": {
        "label_zh": "流程", "label_en": "procedure",
        "allow_failed_run": False, "allow_user_confirmed": False,
        "weak_injection": False, "injection_priority": 0.04,
        "decay_half_life_days": 180.0,
        "trial_max_injections": None, "trial_ttl_days": None,
        "promote_verified": None,
    },
    "error_lesson": {
        "label_zh": "错误教训", "label_en": "error lesson",
        "allow_failed_run": True, "allow_user_confirmed": False,
        # 弱注入: 避坑规则来自失败, 未经成功验证前只以低优先级摘要出现,
        # 避免一条错误归因长期主导注入; 成功验证达到门槛后转正。
        "weak_injection": True, "injection_priority": -0.06,
        "decay_half_life_days": 90.0,
        "trial_max_injections": 8, "trial_ttl_days": 45,
        "promote_verified": 2,
    },
    "preference": {
        "label_zh": "偏好", "label_en": "preference",
        "allow_failed_run": False, "allow_user_confirmed": True,
        "weak_injection": False, "injection_priority": 0.03,
        "decay_half_life_days": 365.0,
        "trial_max_injections": None, "trial_ttl_days": 90,
        "promote_verified": 2,
    },
}

# 弱注入摘要上限(字符): 避坑规则只给要点, 不占满注入预算。
WEAK_INJECTION_MAX_CHARS = 280


def canonical_type(raw_type: str | None = None, item: dict | None = None) -> str:
    """任意旧/新类型 → 五类之一; item 给定时优先读 content.memory_type。"""
    if item:
        stored = (item.get("content") or {}).get("memory_type")
        if stored in CANONICAL_TYPES:
            return stored
        raw_type = raw_type or item.get("item_type")
    return LEGACY_TYPE_MAP.get(str(raw_type or "rule").strip().lower(), "convention")


def policy_for(raw_type: str | None = None, item: dict | None = None) -> dict:
    return TYPE_POLICY[canonical_type(raw_type, item)]


def is_weak(item: dict) -> bool:
    """弱注入状态: 错误教训且尚未转正(content.weak_injection 未清除)。"""
    content = item.get("content") or {}
    if "weak_injection" in content:
        return bool(content["weak_injection"])
    return canonical_type(item=item) == "error_lesson" \
        and item.get("status") == "monitored"


def decay_factor(item: dict, now: datetime.datetime | None = None) -> float:
    """按类型半衰期的时近衰减(0~1); 无 created_at 时为中性 0.5。"""
    # 常用旧主题不因变旧衰减: 以最近使用与创建的较晚者计龄
    created = max(str(item.get("created_at") or ""),
                  str(item.get("last_used_at") or "")) or None
    if not created:
        return 0.5
    try:
        dt = datetime.datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except ValueError:
        return 0.5
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    age_days = max(0.0, (now - dt).total_seconds() / 86400.0)
    half = policy_for(item=item)["decay_half_life_days"]
    # 通用学习长期保留: 已验证成功延展半衰期(间隔重复), 回归缩短
    from ..learning.general import effective_half_life
    half = effective_half_life(half, int(item.get("verified_outcomes") or 0),
                               int(item.get("regression_count") or 0))
    factor = math.pow(0.5, age_days / half)
    # 技能进化(B): 艾宾浩斯强度保留率调制衰减——久未确定性通过的技能
    # 排序自然沉底; 无强度记录的旧记忆行为不变。
    strength = item.get("strength") or (item.get("content") or {}).get("strength")
    if strength:
        from ..learning.skill_evolution import retention
        factor *= 0.5 + 0.5 * retention(strength, now)
    return round(factor, 4)


def type_summary(memories: list[dict]) -> dict:
    """按五类统计记忆数/状态/弱注入数(仪表盘与 health 用)。"""
    out = {t: {"total": 0, "active": 0, "monitored": 0, "weak": 0}
           for t in CANONICAL_TYPES}
    for m in memories or []:
        slot = out[canonical_type(item=m)]
        slot["total"] += 1
        if m.get("status") in ("active", "monitored"):
            slot[m["status"]] += 1
        if is_weak(m):
            slot["weak"] += 1
    return out

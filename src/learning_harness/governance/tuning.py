# -*- coding: utf-8 -*-
"""tuning — 合同自调参(M5): 受限、审计、可回滚。

根据学习健康指标对合同试用参数做小步调整: 每步至多 ±1, 且永远钳制在
BOUNDS 内; 样本不足时不调(证据不足不奖惩, 与合同纪律一致)。应用与
回滚都写审计(approvals, actor="contract"), 回滚恢复上一次应用前的参数。
自调参只动试用/晋级/回滚门槛, 不动准入安全条款(证据/范围/风险)。
"""
from __future__ import annotations

BOUNDS = {
    "contract_trial_max_injections": (3, 10),
    "contract_trial_ttl_days": (7, 90),
    "contract_promote_verified": (2, 5),
    "contract_rollback_regressions": (1, 4),
}
MIN_SAMPLE = 10          # 提案样本不足不调参
TUNED = "CONTRACT_TUNED"
TUNE_ROLLBACK = "CONTRACT_TUNE_ROLLBACK"


def clamp_params(params: dict) -> dict:
    out = {}
    for key, (lo, hi) in BOUNDS.items():
        if key in params:
            out[key] = max(lo, min(hi, int(params[key])))
    return out


def propose_tuning(health: dict, current: dict) -> dict:
    """健康指标 → 调参建议 {changes, rationale, current, proposed}。

    规则(确定性, 小步):
    - 试用耗尽多(TRIAL_EXHAUSTED)且晋级少 → 注入上限 +1(给试用更多机会)
    - 回滚多于晋级 → 晋级门槛 +1 且回滚门槛 -1(更谨慎)
    - 注入后验证率高(≥0.7)且有晋级 → 晋级门槛 -1(加速转正)
    - 准入率过低(<0.2)且样本足 → TTL +7(观察期太短可能误杀)
    """
    cur = {k: int(current.get(k, BOUNDS[k][0])) for k in BOUNDS}
    cur = {**cur, **clamp_params(cur)}
    total = int(health.get("proposals_total") or 0)
    if total < MIN_SAMPLE:
        return {"changes": {}, "rationale": [f"样本 {total} < {MIN_SAMPLE}, 不调参"],
                "current": cur, "proposed": dict(cur)}
    reasons = health.get("reason_code_distribution") or {}
    promotions = int(health.get("promotions") or 0)
    rollbacks = int(health.get("rollbacks") or 0)
    exhausted = int(reasons.get("CONTRACT_TRIAL_EXHAUSTED") or 0)
    proposed = dict(cur)
    rationale: list[str] = []
    if exhausted >= 3 and promotions <= exhausted:
        proposed["contract_trial_max_injections"] += 1
        rationale.append(f"试用耗尽 {exhausted} 次而晋级 {promotions} 次, 注入上限 +1")
    if rollbacks > promotions and rollbacks >= 2:
        proposed["contract_promote_verified"] += 1
        proposed["contract_rollback_regressions"] -= 1
        rationale.append(f"回滚 {rollbacks} > 晋级 {promotions}, 晋级更严/回滚更灵敏")
    rate = health.get("injection_verified_rate")
    if rate is not None and rate >= 0.7 and promotions >= 1 \
            and rollbacks <= promotions:
        proposed["contract_promote_verified"] -= 1
        rationale.append(f"注入后验证率 {rate}, 晋级门槛 -1 加速转正")
    admission = health.get("admission_rate")
    if admission is not None and admission < 0.2:
        proposed["contract_trial_ttl_days"] += 7
        rationale.append(f"准入率 {admission} 过低, 试用 TTL +7 天")
    proposed = {**proposed, **clamp_params(proposed)}
    changes = {k: {"from": cur[k], "to": proposed[k]}
               for k in BOUNDS if proposed[k] != cur[k]}
    if not changes:
        rationale.append("指标在健康区间或已达参数边界, 无需调整")
    return {"changes": changes, "rationale": rationale,
            "current": cur, "proposed": proposed}

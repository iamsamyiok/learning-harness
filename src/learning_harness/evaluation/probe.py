# -*- coding: utf-8 -*-
"""probe — 长期保留与泛化边界探针协议(研究建议 3)。

固定探针集分四层: source(源任务)/near(近迁移改写)/far(远迁移)/
negative(负例, 不应注入)。定期在记忆库副本上重测, 报告分层注入率
与负例误注入率(负迁移代理), 而非单点平均。注入层探针不调模型,
确定性可复现; 任务层成功率由调用方 outcome_fn 提供(真跑才算)。
原库只读: 本模块只接受 items 列表/副本, 不写库。
"""
from __future__ import annotations

TIERS = ("source", "near", "far", "negative")


def probe_case(goal: str, tier: str, expect_ids: list[str] | None = None,
               task_type: str | None = None) -> dict:
    if tier not in TIERS:
        raise ValueError(f"tier 必须是 {TIERS} 之一, 收到 {tier!r}")
    return {"goal": goal, "tier": tier,
            "expect_ids": list(expect_ids or []), "task_type": task_type}


def run_probe_suite(retriever, cases: list[dict], *,
                    outcome_fn=None) -> dict:
    """对探针集逐条检索(不记 usage), 分层汇总。

    每条: expect_ids 全注入=hit; negative 层任一注入=false_injection。
    outcome_fn(case, injected_ids)->bool|None 可选真跑判定, None 不计。
    返回分层 {n, hit_rate, false_injection_rate, outcome_rate} 与逐条明细。
    """
    rows = []
    for case in cases:
        result = retriever.retrieve(case["goal"],
                                    task_type=case.get("task_type"),
                                    record_usage=False)
        injected = [i["id"] for i in result.get("injected") or []]
        expect = case.get("expect_ids") or []
        hit = all(e in injected for e in expect) if expect else None
        outcome = outcome_fn(case, injected) if outcome_fn else None
        rows.append({"goal": case["goal"], "tier": case["tier"],
                     "expect_ids": expect, "injected_ids": injected,
                     "hit": hit, "outcome": outcome,
                     "false_injection": bool(injected)
                     if case["tier"] == "negative" else None})
    tiers: dict[str, dict] = {}
    for tier in TIERS:
        subset = [r for r in rows if r["tier"] == tier]
        hits = [r["hit"] for r in subset if r["hit"] is not None]
        outcomes = [r["outcome"] for r in subset if r["outcome"] is not None]
        false_inj = [r["false_injection"] for r in subset
                     if r["false_injection"] is not None]
        tiers[tier] = {
            "n": len(subset),
            "hit_rate": round(sum(hits) / len(hits), 4) if hits else None,
            "false_injection_rate": (round(sum(false_inj) / len(false_inj), 4)
                                     if false_inj else None),
            "outcome_rate": (round(sum(outcomes) / len(outcomes), 4)
                             if outcomes else None),
        }
    # 负迁移代理: 负例误注入率 + 远迁移命中但 outcome 失败率
    far = tiers["far"]
    return {"tiers": tiers, "rows": rows,
            "negative_transfer_proxy": tiers["negative"]["false_injection_rate"],
            "far_hit_rate": far["hit_rate"],
            "boundary_note": "注入层探针只证检索边界, 不证任务成功/长期保留;"
                             "outcome_rate 仅在真跑 outcome_fn 时成立"}


def retention_curve(snapshots: list[dict]) -> list[dict]:
    """多时点探针结果 → 保留曲线行(每时点分层 hit/误注入)。

    snapshots: [{label, suite: run_probe_suite 返回值}]。只做汇总,
    不外推: 时点不足 2 个时曲线无趋势含义, 调用方如实标注。
    """
    rows = []
    for snap in snapshots:
        tiers = (snap.get("suite") or {}).get("tiers") or {}
        row = {"label": snap.get("label", "")}
        for tier in TIERS:
            row[f"{tier}_hit"] = (tiers.get(tier) or {}).get("hit_rate")
        row["negative_false_injection"] = (
            tiers.get("negative") or {}).get("false_injection_rate")
        rows.append(row)
    return rows

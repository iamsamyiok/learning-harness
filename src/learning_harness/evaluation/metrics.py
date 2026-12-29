# -*- coding: utf-8 -*-
"""metrics — 指标计算与学习效果报告(EVA-001~009)。

每个 run 记录的字段: outcome / passed / status / error_code / latency_ms /
memory_injected(bool/list)。样本不足时报告写"探索性", 不宣称显著提升。
"""
from __future__ import annotations

from collections import Counter
import math


def compute_all_metrics(runs: list[dict]) -> dict:
    total = len(runs)
    if total == 0:
        return {"total": 0, "note": "无样本", "verified": 0, "verified_rate": None,
                "evaluated": 0, "unverified": 0, "errors": {}, "avg_latency_ms": None,
                "memory_injected_runs": 0, "cached_tokens": "unknown"}
    evaluated = [r for r in runs if r.get("passed") is not None]
    verified = sum(1 for r in runs if r.get("passed") is True)
    errors = Counter(r["error_code"] for r in runs if r.get("error_code"))
    def _nums(field):
        # 布尔/inf/nan/负数是脏数据, 不进均值(第79轮探针: inf 延迟曾污染报告)
        return [r[field] for r in runs
                if isinstance(r.get(field), (int, float))
                and not isinstance(r.get(field), bool)
                and math.isfinite(r[field]) and r[field] >= 0]
    latencies = _nums("latency_ms")
    prompt_tokens = _nums("prompt_tokens")
    completion_tokens = _nums("completion_tokens")
    cached = [r.get("cached_tokens") for r in runs]
    known_cached = [c for c in cached if isinstance(c, int) and not isinstance(c, bool) and c >= 0]
    return {
        "total": total,
        "evaluated": len(evaluated),
        "unverified": sum(1 for r in runs if r.get("passed") is not True),
        "verified": verified,
        "verified_rate": round(verified / total, 3),
        "repeat_errors": {k: v for k, v in errors.items() if v > 1},
        "avg_latency_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
        "avg_prompt_tokens": (round(sum(prompt_tokens) / len(prompt_tokens), 1)
                              if prompt_tokens else None),
        "total_prompt_tokens": int(sum(prompt_tokens)) if prompt_tokens else None,
        "avg_completion_tokens": (round(sum(completion_tokens) / len(completion_tokens), 1)
                                  if completion_tokens else None),
        "memory_injected_runs": sum(1 for r in runs if r.get("memory_injected")),
        "cached_tokens": (f"{sum(known_cached)}/{sum(r.get('prompt_tokens') or 0 for r in runs)}"
                          if known_cached else "unknown"),
        "cost_usd": "unknown",  # 免费档无价格, 不估算
    }


MIN_SAMPLE = 10
CEILING_RATE = 0.95      # 无记忆组通过率已到这个水平 = 没有提升空间, 这组任务测不出记忆的作用


def learning_effectiveness_report(baseline: list[dict], candidate: list[dict]) -> dict:
    """EVA-006/009: 同一基准任务集、有/无记忆 配对比较。"""
    b, c = compute_all_metrics(baseline), compute_all_metrics(candidate)
    n = min(b["total"], c["total"])
    report = {"baseline": b, "candidate": c, "sample_size": n}
    if n == 0:
        report["verdict"] = "无法评估: 无样本"
    elif c["memory_injected_runs"] == 0:
        report["verdict"] = "无法评估: 候选组没有注入任何记忆(知识库为空或都不适用)"
    elif n < MIN_SAMPLE:
        report["verdict"] = f"探索性: 样本不足(n={n} < {MIN_SAMPLE}), 不能据此宣称学习效果"
    else:
        delta = (c["verified_rate"] or 0) - (b["verified_rate"] or 0)
        if delta >= 0.10:
            report["verdict"] = "初步有效(通过率 +{:.0%})".format(delta)
        elif delta <= -0.10:
            report["verdict"] = "退化(通过率 {:.0%}): 需要检查已发布的记忆".format(delta)
        elif (b["verified_rate"] or 0) >= CEILING_RATE:
            # 两组几乎全过: 是任务太简单, 不是"可能有效只是被噪声盖住" —— 两个方向都不能下结论
            report["verdict"] = ("天花板: 无记忆组通过率已达 {:.0%}, 没有提升空间 —— 这组任务对这个模型太简单, "
                                 "测不出记忆的作用(既不能说有效, 也不能说没用); 换更难或验收更严的任务再测"
                                 ).format(b["verified_rate"])
        else:
            report["verdict"] = "效果不确定: 变化在噪声范围内(Δ={:+.0%})".format(delta)
        report["delta"] = round(delta, 3)
    from ..memory.advanced import longitudinal_report
    report["longitudinal"] = {
        "baseline": longitudinal_report(baseline),
        "candidate": longitudinal_report(candidate),
    }
    report["conditions"] = "同一基准任务集 / 同一模型与参数 / 每任务独立工作区 / 候选组注入 active+试用记忆"
    report["negative_cases"] = sorted({
        str(r.get("task_id")) for r in candidate
        if r.get("passed") is False and r.get("task_id") is not None})
    return report

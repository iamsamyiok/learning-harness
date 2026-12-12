# l5_strategy/shadow.py — L5 策略记忆: 影子模式(不改真实执行, 先计算候选会怎样决策)
from __future__ import annotations

import json
import time


class ShadowStrategy:
    """L5 策略记忆: 候选策略在影子模式运行, 不影响真实执行。
    激活条件: ≥最小样本, 明确目标指标, 最大调整幅度, 冷却时间, 回滚条件。
    安全策略不可通过策略更新放宽(v5 §7.4)。"""

    def __init__(self):
        self.shadows: list[dict] = []
        self.cooldown_until = 0
        self.max_adjustment = 0.1

    def record(self, real: str, shadow: str, context: dict) -> dict:
        entry = {"real": real, "shadow": shadow, "context": json.dumps(context, ensure_ascii=False)[:200],
                 "agree": real == shadow, "ts": time.time()}
        self.shadows.append(entry)
        return entry

    def summary(self) -> dict:
        total = len(self.shadows)
        if total == 0:
            return {"total": 0, "note": "无影子样本"}
        agree = sum(1 for s in self.shadows if s["agree"])
        disagreements = [{"real": s["real"], "shadow": s["shadow"]} for s in self.shadows if not s["agree"]]
        return {"total": total, "agreement_rate": round(agree / total, 3),
                "disagreements": disagreements[:5],
                "ready_for_activation": total >= 20 and agree / total >= 0.8,
                "note": f"需 ≥20 样本且一致率 ≥80% 才可考虑激活"}

    def recommend_adjustment(self, metric: str, current: float, candidate: float,
                             min_samples: int = 20, max_delta: float = 0.1) -> dict | None:
        """策略调整建议(仅建议, 不自动执行)。"""
        if len(self.shadows) < min_samples:
            return None
        delta = candidate - current
        if abs(delta) > max_delta:
            delta = max_delta if delta > 0 else -max_delta
        return {"metric": metric, "current": current, "recommended": current + delta,
                "delta": round(delta, 3), "cooldown_s": 3600,
                "rollback_if": "metric drops > 0.05 within 24h",
                "note": "影子模式建议, 需用户审批后才能生效"}

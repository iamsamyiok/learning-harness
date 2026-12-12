# evaluation/regression.py — EVA-007 规则回归检测和回滚建议
from __future__ import annotations

import json

from ..persistence.repositories import MemoryRepo


class RegressionDetector:
    """检测发布后的规则是否造成退化(EVA-007)。
    方法: 对比规则 active 前后的任务通过率。"""

    def __init__(self, memory: MemoryRepo):
        self.memory = memory

    def check(self, item_id: str, pre_rate: float, post_rate: float, min_samples: int = 5) -> dict:
        if post_rate < pre_rate - 0.1:  # 下降超过 10%
            return {
                "regression_detected": True,
                "item_id": item_id,
                "pre_rate": pre_rate,
                "post_rate": post_rate,
                "delta": round(post_rate - pre_rate, 3),
                "recommendation": "建议回滚该规则",
            }
        return {"regression_detected": False, "item_id": item_id,
                "pre_rate": pre_rate, "post_rate": post_rate}

    def batch_check(self, rules: list[dict]) -> list[dict]:
        results = []
        for r in rules:
            if r.get("regression_count", 0) > 0:
                results.append(self.check(
                    r.get("id", ""), r.get("pre_rate", 0.5), r.get("post_rate", 0.5)))
        return results

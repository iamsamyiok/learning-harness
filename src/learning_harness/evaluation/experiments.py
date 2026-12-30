# -*- coding: utf-8 -*-
"""experiments — EVA-005/006/010: 基准任务集上的 有/无记忆 配对实验 + 影子模式。"""
from __future__ import annotations

import json
import re
import os
import time

from .metrics import learning_effectiveness_report


class ExperimentRunner:
    def __init__(self, dataset, results_dir: str):
        self.dataset = dataset
        self.results_dir = results_dir
        os.makedirs(results_dir, exist_ok=True)

    async def run_paired(self, execute, runs_per_task: int = 1, label: str = "paired",
                         sink: dict | None = None) -> dict:
        if isinstance(runs_per_task, bool) or not isinstance(runs_per_task, int) \
                or runs_per_task < 1:
            raise ValueError("runs_per_task 应是 ≥1 的整数")
        label = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(label or "paired")).strip(".-") or "paired"
        """execute(goal, acceptance, use_memory, task_id, repeat) -> awaitable dict
        返回记录需含 passed / latency_ms / memory_injected / error_code。
        同一任务集、同一模型、每轮各自独立工作区: 唯一差别是候选组注入 active 记忆。
        sink(可选): 放入两组记录的实时引用, 实验中途被中止时已跑完的部分不丢。"""
        baseline: list[dict] = []
        candidate: list[dict] = []
        if sink is not None:
            sink["baseline"], sink["candidate"] = baseline, candidate
        for task in self.dataset.tasks:
            for repeat in range(runs_per_task):
                # 交替先后顺序, 抵消限速/缓存随时间的漂移
                order = ((False, baseline), (True, candidate)) if repeat % 2 == 0 \
                    else ((True, candidate), (False, baseline))
                for use_memory, bucket in order:
                    record = await execute(task["goal"], task["acceptance"], use_memory,
                                           task["task_id"], repeat)
                    bucket.append({"task_id": task["task_id"], **record})
        report = learning_effectiveness_report(baseline, candidate)
        per_task: dict[str, dict] = {}
        for tid in {r["task_id"] for r in baseline}:
            per_task[tid] = {
                "baseline_pass": sum(1 for r in baseline if r["task_id"] == tid and r["passed"]),
                "candidate_pass": sum(1 for r in candidate if r["task_id"] == tid and r["passed"]),
            }
        result = {"label": label, "dataset_version": self.dataset.version,
                  "runs_per_task": runs_per_task, "started_note": time.strftime("%Y-%m-%d %H:%M:%S"),
                  "report": report, "per_task": per_task,
                  "baseline_runs": baseline, "candidate_runs": candidate}
        path = os.path.join(self.results_dir, f"experiment-{time.strftime('%Y%m%d-%H%M%S')}-{label}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=1, default=str)
        result["path"] = path
        return result


class ShadowMode:
    """EVA-010 / L5: 影子策略只记录"候选策略会怎么决定", 从不改变真实执行。
    样本足够且一致率高时才建议激活; 建议本身也需要用户审批。"""

    MIN_SAMPLES = 20
    MIN_AGREEMENT = 0.8

    def __init__(self):
        self.records: list[dict] = []

    def record(self, real: str, shadow: str, context: dict | None = None) -> dict:
        entry = {"real": real, "shadow": shadow, "agree": real == shadow,
                 "context": context or {}, "ts": time.time()}
        self.records.append(entry)
        return entry

    def summary(self) -> dict:
        total = len(self.records)
        if total == 0:
            return {"total": 0, "agreement_rate": None, "ready_for_activation": False,
                    "note": "无影子样本"}
        agree = sum(1 for r in self.records if r["agree"])
        rate = agree / total
        return {"total": total, "agreement_rate": round(rate, 3),
                "disagreements": [r for r in self.records if not r["agree"]][:10],
                "ready_for_activation": total >= self.MIN_SAMPLES and rate >= self.MIN_AGREEMENT,
                "note": (f"需 ≥{self.MIN_SAMPLES} 个样本且一致率 ≥{self.MIN_AGREEMENT:.0%} 才建议激活; "
                         "激活仍需用户审批")}

    def recommend_adjustment(self, metric: str, current: float, candidate: float,
                             max_delta: float = 0.1) -> dict | None:
        """只给建议: 调整幅度封顶、带冷却时间与回滚条件。"""
        if len(self.records) < self.MIN_SAMPLES:
            return None
        delta = max(-max_delta, min(max_delta, candidate - current))
        return {"metric": metric, "current": current, "recommended": round(current + delta, 4),
                "delta": round(delta, 4), "cooldown_s": 3600,
                "rollback_if": f"{metric} 在 24h 内下降超过 0.05",
                "note": "影子模式建议, 未生效"}

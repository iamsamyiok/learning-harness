# -*- coding: utf-8 -*-
"""self_correction — 自纠隔离回归 + TTL 复用统计(Quick 评审项4)。

模型照错惯例后自纠成功: 旧行为不记回归(没造成失败), 轨迹也
没沉淀, 同类错无回归用例。现把自纠轨迹记入隔离 JSONL
(data_dir/self-correction.jsonl): 只作回归候选库, 不进正式
学习合同、不注入、不晋升——隔离性由存储位置保证(不在记忆库)。
全自动记录与判定, 无人工确认队列。
TTL 复用统计: 试用记忆退役前平均注入次数/存活分布, 量化
错经验在淘汰前的复用窗口。
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from pathlib import Path


def store_path(data_dir) -> Path:
    return Path(data_dir) / "self-correction.jsonl"


def record_self_correction(data_dir, *, run_id: str = "",
                           memory_ids: list | None = None,
                           kind: str = "repair_recovered",
                           detail: str = "") -> bool:
    """记一条自纠轨迹(隔离存储)。detail 截断, 不存全文/密钥形态
    由调用方保证只传类别与检查名。写失败吞掉不挡主流程。"""
    row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "run_id": str(run_id or ""), "kind": str(kind or ""),
           "memory_ids": [str(m) for m in (memory_ids or [])][:12],
           "detail": str(detail or "")[:200],
           "isolated": True, "injected": False}
    try:
        p = store_path(data_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def read_cases(data_dir) -> list[dict]:
    rows = []
    try:
        for line in store_path(data_dir).read_text(
                encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                rows.append(r)
    except OSError:
        pass
    return rows


def regression_coverage(data_dir, repaired_runs: int) -> dict:
    """自纠案例纳入回归比例: 已记录案例 / 发生自纠的运行数。"""
    cases = read_cases(data_dir)
    if repaired_runs <= 0:
        return {"cases": len(cases), "repaired_runs": repaired_runs,
                "coverage": None, "verdict": "无自纠运行, 不下结论"}
    return {"cases": len(cases), "repaired_runs": repaired_runs,
            "coverage": round(min(1.0, len(cases) / repaired_runs), 3),
            "verdict": "隔离回归候选库, 不进学习合同不注入"}


def ttl_reuse_stats(items: list[dict]) -> dict:
    """试用/退役记忆复用窗口: 注入次数分布 + 状态分布。

    items 为记忆条目 dict(usage_count/status/expires_at)。
    量化错经验淘汰前被复用几次; 样本不足不下结论。"""
    trial = [i for i in items or []
             if i.get("status") in ("monitored", "deprecated",
                                    "rolled_back")]
    uses = [int(i.get("usage_count") or 0) for i in trial]
    by_status: dict[str, int] = {}
    for i in trial:
        by_status[str(i.get("status"))] = \
            by_status.get(str(i.get("status")), 0) + 1
    if len(trial) < 5:
        return {"n": len(trial), "by_status": by_status,
                "verdict": f"样本 {len(trial)} 不足 5, 不下结论"}
    return {"n": len(trial), "by_status": by_status,
            "mean_injections": round(statistics.mean(uses), 2),
            "median_injections": statistics.median(uses),
            "max_injections": max(uses),
            "verdict": "退役前平均复用次数即错经验暴露窗口"}

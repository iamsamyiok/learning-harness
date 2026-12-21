# -*- coding: utf-8 -*-
"""usefulness — 按有用程度保留旧记忆主题(Qwen Code 式私有索引排序)。

借思想不借代码: 记录记忆使用情况, 私有索引按有用程度而非新旧排序,
常用旧主题不因变旧被挤出。效用 = 已验证成功率(Beta 平滑)为主,
注入频次(对数饱和)与最近使用新鲜度为辅, 回归重罚。去留判定只产
保留/归档候选建议带原因码, 不直接删除, 生效仍经学习合同。
"""
from __future__ import annotations

import datetime
import math


def _parse(ts) -> datetime.datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)


def usefulness_score(item: dict, now: datetime.datetime | None = None) -> float:
    """0~1 有用程度: 成功率 0.55 + 频次 0.25 + 最近使用 0.20。"""
    verified = int(item.get("verified_outcomes") or 0)
    regressions = int(item.get("regression_count") or 0)
    usage = int(item.get("usage_count") or 0)
    support = len(item.get("support_runs") or [])
    success = (1.0 + verified + 0.5 * support) / (
        2.0 + verified + 0.5 * support + 1.5 * regressions)
    if usage >= 5 and verified == 0:
        success *= 0.8  # 常被注入却从未验证成功 ≠ 有用
    frequency = min(1.0, math.log1p(usage) / math.log1p(20))
    last = _parse(item.get("last_used_at"))
    if last is None:
        freshness = 0.3 if usage else 0.0
    else:
        now = now or datetime.datetime.now(datetime.timezone.utc)
        age_days = max(0.0, (now - last).total_seconds() / 86400.0)
        freshness = math.pow(0.5, age_days / 90.0)
    return round(0.55 * success + 0.25 * frequency + 0.20 * freshness, 4)


def topic_of(item: dict) -> str:
    scope = item.get("scope") or {}
    return str(scope.get("topic") or item.get("item_type")
               or (item.get("content") or {}).get("memory_type") or "general")


def rank_private_index(items: list[dict], capacity: int = 50,
                       now: datetime.datetime | None = None) -> dict:
    """私有索引按效用排序截断: 常用旧主题保留, 新但无用者先出局。

    同主题多条时主题效用取最高条目, 保证主题不被单条新记忆挤掉。
    返回 kept/evicted(带效用与原因码), evicted 只是归档候选不删除。
    """
    scored = [{**it, "usefulness": usefulness_score(it, now),
               "topic": topic_of(it)} for it in items]
    scored.sort(key=lambda x: (-x["usefulness"], x.get("created_at", "")))
    capacity = max(0, int(capacity))
    kept, evicted = [], []
    for row in scored:
        if len(kept) < capacity:
            kept.append({**row, "reason_code": "USEFULNESS_KEPT"})
        else:
            evicted.append({**row, "reason_code": "USEFULNESS_EVICTED"})
    topics: dict[str, float] = {}
    for row in scored:
        topics[row["topic"]] = max(topics.get(row["topic"], 0.0),
                                   row["usefulness"])
    return {"kept": kept, "evicted": evicted,
            "topics": [{"topic": t, "usefulness": u} for t, u in
                       sorted(topics.items(), key=lambda kv: -kv[1])]}


def retention_decision(item: dict,
                       now: datetime.datetime | None = None) -> dict:
    """惯例去留按效用判定: 高效用旧记忆明确保护, 低效用才归档候选。"""
    score = usefulness_score(item, now)
    usage = int(item.get("usage_count") or 0)
    if score >= 0.55:
        return {"action": "keep", "usefulness": score,
                "reason_code": "USEFULNESS_PROTECTED"}
    if usage >= 5 and score < 0.35:
        return {"action": "archive_candidate", "usefulness": score,
                "reason_code": "USEFULNESS_LOW"}
    return {"action": "keep", "usefulness": score,
            "reason_code": "USEFULNESS_OK"}

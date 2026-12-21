# -*- coding: utf-8 -*-
"""dreaming — 空闲记忆巩固(吸收批次 F, Mem0/Letta 思想)。

借 Mem0(记忆抽取/巩固/更新)与 Letta(空闲时后台整理记忆)的思想,
不借代码: 用户不在用时(或手动触发), 把散落的经验整理成更可迁移
的形态 —— 但整理产物仍是学习候选, 必须经自动学习合同准入,
dreaming 本身没有发布权:

1. 跨任务经验: 经验图提取(≥2 任务 + ≥2 已验证, 无冲突)候选;
2. 合并抽象: 同主题簇归纳通用规则候选(成员累计已验证 ≥2 且
   无冲突关系; 证据不足只记录不发布);
3. 低效用清单: credit 判定建议退役的记忆只列出报告, 不自动删除
   (退役走合同生命周期/人工 forget, dreaming 不越权)。

触发: 手动(CLI dream run / API / SDK)或定时空闲(serve 后台循环
按配置间隔检查: 距上次 dreaming ≥ 间隔 且距最近一次运行 ≥ 空闲
分钟才跑; 状态落数据目录 dreaming.json, 原子写)。不联网、不调
模型 —— 纯确定性整理, 结果可复现、可审计。
"""
from __future__ import annotations

import datetime
import json
import os

from ..governance import contract as contract_mod

MIN_VERIFIED = 2        # 巩固候选证据门槛: 成员累计已验证成功 ≥2
MAX_CANDIDATES = 10     # 单轮最多提交的巩固候选(防一口气刷屏)


def dreaming_path(data_dir: str) -> str:
    return os.path.join(data_dir, "dreaming.json")


class DreamState:
    """dreaming 状态: 上次运行时间 + 最近轮次摘要(封顶保留)。"""

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {"last_run_at": None, "runs": []}

    def status(self) -> dict:
        data = self._load()
        runs = data.get("runs") or []
        return {"last_run_at": data.get("last_run_at"),
                "runs_total": len(runs),
                "last_run": runs[-1] if runs else None}

    def published_titles(self) -> set[str]:
        """历轮已发布巩固候选标题: 防每轮重复提交同一整理结果。"""
        return {str(t) for t in (self._load().get("published_titles") or [])}

    def record(self, summary: dict, now: datetime.datetime | None = None,
               published_titles: list[str] | None = None) -> dict:
        from ..core.fsutil import atomic_write_text
        moment = now or datetime.datetime.now(datetime.timezone.utc)
        data = self._load()
        entry = {"ran_at": moment.isoformat(timespec="seconds"),
                 **{k: summary.get(k) for k in
                    ("trigger", "candidates", "published", "preview",
                     "low_utility")}}
        data["last_run_at"] = entry["ran_at"]
        if published_titles:
            merged = list(data.get("published_titles") or [])
            for title in published_titles:
                if title not in merged:
                    merged.append(title)
            data["published_titles"] = merged[-200:]
        data["runs"] = (data.get("runs") or [])[-50:] + [entry]
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        atomic_write_text(self.path, json.dumps(data, ensure_ascii=False,
                                                indent=1))
        return entry


def _parse_ts(value) -> datetime.datetime | None:
    if not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def should_dream(now: datetime.datetime, *, last_run_at=None,
                 last_activity_at=None, interval_hours: float = 24.0,
                 idle_minutes: float = 30.0, enabled: bool = True) -> dict:
    """定时空闲判定(纯函数): 开关开 + 距上次 ≥ 间隔 + 空闲够久。

    last_activity_at 为空(从未运行)视为已空闲; 时间解析失败
    fail-closed 不跑, 免得状态损坏时反复触发。"""
    if not enabled:
        return {"due": False, "reason": "dreaming 已关闭"}
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    last_run = _parse_ts(last_run_at) if last_run_at else None
    if last_run_at and last_run is None:
        return {"due": False, "reason": "上次 dreaming 时间损坏, 不自动跑"}
    if last_run is not None and (
            now - last_run).total_seconds() < float(interval_hours) * 3600:
        return {"due": False, "reason": "距上次整理未到间隔"}
    last_act = _parse_ts(last_activity_at) if last_activity_at else None
    if last_activity_at and last_act is None:
        return {"due": False, "reason": "最近活动时间损坏, 不自动跑"}
    if last_act is not None and (
            now - last_act).total_seconds() < float(idle_minutes) * 60:
        return {"due": False, "reason": "用户刚用过, 还不空闲"}
    return {"due": True, "reason": "已空闲且到整理间隔"}


def consolidation_candidates(memories: list[dict],
                             graph_candidates: list[dict] | None = None,
                             limit: int = MAX_CANDIDATES,
                             exclude_titles: set[str] | None = None) -> list[dict]:
    """确定性巩固候选池: 图提取(已达标) + 合并抽象(证据达标)。

    每条 {candidate, source, sufficient, reason_code, member_ids};
    sufficient=False 的只预览, 调用方不得发布。标题与现有可注入
    记忆重复的跳过(已巩固过, 不重复提交)。"""
    from ..learning.abstraction import abstract_candidates
    existing_titles = {str(m.get("title") or "").strip()
                       for m in memories or []
                       if m.get("status") in ("active", "monitored")}
    existing_titles |= {str(t).strip() for t in (exclude_titles or set())}
    by_id = {m["id"]: m for m in memories or []}
    out: list[dict] = []
    seen: set[str] = set()

    def add(candidate: dict, source: str, sufficient: bool,
            member_ids: list[str]):
        title = str(candidate.get("title") or "").strip()
        if not title or title in seen or title in existing_titles:
            return
        seen.add(title)
        out.append({"candidate": candidate, "source": source,
                    "sufficient": bool(sufficient),
                    "member_ids": member_ids,
                    "reason_code": (contract_mod.DREAMING_CONSOLIDATED
                                    if sufficient else
                                    contract_mod.DREAMING_INSUFFICIENT)})

    for entry in graph_candidates or []:
        add(entry["candidate"], "graph", bool(entry.get("sufficient")),
            [str((by_id.get(mid) or {}).get("id") or mid)
             for mid in (entry["candidate"].get("evidence_refs") or [])])
    # 巩固产物本身不再作抽象成员: 否则簇逐轮膨胀、标题逐轮变化,
    # 每轮都重复提交同一整理结果
    raw_memories = [m for m in memories or []
                    if not str(m.get("title") or "").startswith(
                        ("通用规则", "跨任务经验"))]
    for group in abstract_candidates(raw_memories):
        members = [by_id[mid] for mid in group["member_ids"] if mid in by_id]
        verified = sum(int(m.get("verified_outcomes") or 0) for m in members)
        has_conflict = any(r.get("relation") == "conflicts"
                           for r in group.get("relations") or [])
        add(group["candidate"], "abstraction",
            verified >= MIN_VERIFIED and not has_conflict,
            list(group["member_ids"]))
    # 达标的排前面, 单轮封顶
    out.sort(key=lambda e: not e["sufficient"])
    return out[:max(0, int(limit))]


def low_utility_report(memories: list[dict]) -> list[dict]:
    """低效用清单(只报告不处置): credit 判定建议退役的记忆。"""
    from .advanced import credit_decision
    out = []
    for m in memories or []:
        if m.get("status") not in ("active", "monitored"):
            continue
        decision = credit_decision(m)
        if decision["action"] == "retire_low_utility":
            out.append({"memory_id": m["id"], "title": m.get("title", ""),
                        "utility": decision["utility"],
                        "reason_code": decision["reason_code"]})
    return out


def run_dreaming(*, memories: list[dict], submit,
                 graph_candidates: list[dict] | None = None,
                 state: DreamState | None = None,
                 trigger: str = "manual", publish: bool = True,
                 now: datetime.datetime | None = None) -> dict:
    """跑一轮 dreaming: 候选 →(达标且 publish)经合同提交 → 记状态。

    submit(candidate) -> 处置 list(调用方接 ProposalService 合同);
    证据不足候选永远只预览。返回人话摘要 + 明细。"""
    candidates = consolidation_candidates(
        memories, graph_candidates,
        exclude_titles=state.published_titles() if state else None)
    results = []
    published = 0
    published_titles: list[str] = []
    for entry in candidates:
        disposition = None
        if publish and entry["sufficient"]:
            disposition = submit(entry["candidate"])
            if disposition and disposition[0].get("status") in (
                    "monitored", "merged_support"):
                published += 1
                published_titles.append(
                    str(entry["candidate"].get("title") or ""))
        results.append({**entry, "disposition": disposition})
    low = low_utility_report(memories)
    summary = {
        "trigger": trigger,
        "candidates": len(results),
        "published": published,
        "preview": sum(1 for r in results if r["disposition"] is None),
        "low_utility": len(low),
        "results": results,
        "low_utility_items": low,
        "plain": (f"整理出 {len(results)} 条巩固候选, {published} 条已通过"
                  f"合同进入试用; {len(low)} 条低效用记忆只报告未处置"),
    }
    if state is not None:
        state.record(summary, now=now, published_titles=published_titles)
    try:
        from ..core.logsys import log_event
        log_event("dreaming", "INFO", summary["plain"],
                  code=contract_mod.DREAMING_CONSOLIDATED,
                  context={"trigger": trigger, "published": published})
    except Exception:
        pass
    return summary

# -*- coding: utf-8 -*-
"""agent124_bridge — Quick 124 三项融入 lh 真实路径的桥(2026-12-31)。

1 调度接路由: 渠道实测成功率经 quick_agent124.Router 评分, 作
  RouteStats.order 同档内次序(冷启动无样本时分数相等, 不改原顺序)。
2 记忆接合同: 学习候选先过 quick_agent124 合同 schema 类型校验,
  类型错位(如 scope 写成字符串)在 governance 判定前结构化拒绝;
  不替代学习合同条款, 只补类型层。
3 token 压缩: orchestrator 旧工具结果压缩时用 ContextCompressor 的
  抽取摘要保数字/标识符/代码片段(错误行仍由 orchestrator 逐字保留)。
"""
from __future__ import annotations

from .quick_agent124.compression import (
    ApproxWordTokenCounter, ContextCompressor, Message)
from .quick_agent124.contracts import Contract, ContractRegistry, FieldSpec
from .quick_agent124.memory import InMemoryMemoryStore
from .quick_agent124.models import HealthStatus, Target, Task
from .quick_agent124.router import Router
from .quick_agent124.scheduler import ManualClock


# ── 1 调度接路由 ──
def channel_scores(configs: list, views: list[dict]) -> dict[str, float]:
    """渠道 id -> Router 评分。健康度由实测成功率定: 样本>=3 且
    成功率<60% 降为 DEGRADED; 无样本一律 HEALTHY 且成本/延迟/负载
    取同值, 冷启动分数相等不扰动配置顺序。"""
    view_by_id = {v["id"]: v for v in views}
    router = Router(ManualClock())
    for cfg in configs:
        v = view_by_id.get(cfg.id, {})
        attempts = int(v.get("attempts") or 0)
        rate = v.get("success_rate")
        health = (HealthStatus.DEGRADED
                  if attempts >= 3 and rate is not None and rate < 0.60
                  else HealthStatus.HEALTHY)
        router.register_target(Target(
            target_id=cfg.id, capabilities=frozenset({"chat"}),
            cost_per_1k_tokens=1.0, base_latency_ms=100.0,
            health=health, load=0.0))
    decision = router.route(Task(task_id="route-order",
                                 capabilities=frozenset({"chat"})))
    return {c.target_id: (c.score if c.score is not None else -1.0)
            for c in decision.candidates}


# ── 2 记忆接合同 ──
_CANDIDATE_FIELDS = {
    "title": FieldSpec("title", required=False, type=str, nullable=True),
    "content": FieldSpec("content", required=False, type=str, nullable=True),
    "type": FieldSpec("type", required=False, type=str, nullable=True),
    "scope": FieldSpec("scope", required=False, type=dict, nullable=True),
    "steps": FieldSpec("steps", required=False, type=list, nullable=True),
    "evidence_refs": FieldSpec("evidence_refs", required=False,
                               type=list, nullable=True),
    "valid_from": FieldSpec("valid_from", required=False,
                            type=str, nullable=True),
    "valid_until": FieldSpec("valid_until", required=False,
                             type=str, nullable=True),
}


def validate_candidate_schema(raw: dict) -> list[str]:
    """候选已知字段的类型校验, 返回问题清单(空=通过)。
    未知字段不拦(候选结构演进中, 学习合同条款另行判定)。"""
    if not isinstance(raw, dict):
        return ["candidate:not_a_dict"]
    payload = {k: v for k, v in raw.items() if k in _CANDIDATE_FIELDS}
    registry = ContractRegistry()
    registry.register(Contract("learning_candidate", 1,
                               dict(_CANDIDATE_FIELDS)))
    result = registry.get_contract("learning_candidate", 1).validate(payload)
    return [f"{i.field}:{i.code}" for i in result.issues]


# ── 3 token 压缩 ──
def summarize_preserving_facts(text: str, max_tokens: int = 60) -> str:
    """抽取式摘要: 保数字/标识符/代码片段所在句, 压掉填充句。
    经 ContextCompressor 真路径(原文归档进内存合同层, 可还原)。"""
    registry = ContractRegistry()
    from .quick_agent124.pipeline import register_default_contracts
    register_default_contracts(registry)
    store = InMemoryMemoryStore(registry, ManualClock())
    compressor = ContextCompressor(
        ApproxWordTokenCounter(), store, ManualClock(),
        keep_last_turns=0, summary_max_tokens=max_tokens)
    messages = [
        Message("sys", "system", "sys", 0, is_system=True),
        Message("old", "tool", text, 1),
        Message("new", "user", "continue", 2),
    ]
    try:
        result = compressor.compress(messages,
                                     token_budget=max_tokens + 20,
                                     task_id="lh-context")
    except Exception:
        return text[:600]
    for m in result.messages:
        if m.msg_id == "old":
            return m.content
    return text[:600]

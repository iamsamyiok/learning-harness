# -*- coding: utf-8 -*-
"""sdk — Python SDK 门面(对标 Mem0/LangMem 的可编程 API)。

CLI 之外, 其它 Agent/应用可直接编程使用学习能力:

    from learning_harness.sdk import LearningHarness
    lh = LearningHarness(data_dir="./data", namespace="my-project")
    lh.learn_candidate({...}, passed=True, evidence_refs=["step_1"],
                       valid_refs={"step_1"}, task_type="file_task")
    hits = lh.search("创建文件时要注意什么", task_type="file_task")
    print(lh.health())          # 学习健康指标 JSON
    print(lh.decisions())       # 合同决定与原因码

默认全自动合同治理, 无人工审批; 命名空间隔离; local-first SQLite。
"""
from __future__ import annotations

import os

from .governance.approvals import GovernanceService
from .learning.proposals import ProposalService
from .learning.skill_library import skill_candidate_from_trajectory, skill_stats
from .memory.advanced import health_metrics, longitudinal_report
from .learning.curriculum import generate_curriculum
from .memory.retriever import Retriever
from .persistence.database import Database
from .persistence.repositories import (ApprovalRepo, MemoryRepo, ProposalRepo,
                                       RetrievalLogRepo)


class LearningHarnessError(ValueError):
    """SDK 输入错误(可行动信息, 不含密钥)。"""


class LearningHarness:
    """学习/记忆 SDK: 学习、检索、合同决定、健康指标、技能库。

    公共接口(0.6 起稳定, 兼容策略见 docs/api.md):
    learn_candidate / learn_skill_from_trajectory / search / decisions /
    health / longitudinal / skills / curriculum / close, 支持上下文管理器。
    """

    api_version = "1"

    def __init__(self, data_dir: str = "./data", namespace: str = "default",
                 registered_tools: list[str] | None = None,
                 contract_cfg: dict | None = None,
                 min_relevance: float = 0.45, top_k: int = 5,
                 embedding_mode: str = "hash",
                 core_budget_chars: int = 1000):
        if not str(data_dir).strip():
            raise LearningHarnessError("data_dir 不能为空")
        if not 0.0 <= float(min_relevance) <= 1.0:
            raise LearningHarnessError("min_relevance 必须在 0~1 之间")
        if int(top_k) < 1:
            raise LearningHarnessError("top_k 必须 >= 1")
        if embedding_mode not in ("hash", "semantic", "off"):
            raise LearningHarnessError("embedding_mode 必须是 'hash'、'semantic' 或 'off'")
        os.makedirs(data_dir, exist_ok=True)
        self.data_dir = data_dir
        self.namespace = namespace or "default"
        self.db = Database(os.path.join(data_dir, "harness.db"))
        self.memory = MemoryRepo(self.db)
        self.proposals = ProposalRepo(self.db)
        self.approvals = ApprovalRepo(self.db)
        self.retrieval_logs = RetrievalLogRepo(self.db)
        self.governance = GovernanceService(self.proposals, self.memory,
                                            self.approvals,
                                            contract_cfg=contract_cfg)
        self.registered_tools = registered_tools or []
        self.retriever = Retriever(self.memory, self.retrieval_logs,
                                   min_relevance=min_relevance, top_k=top_k,
                                   namespace=self.namespace,
                                   embedding_mode=embedding_mode,
                                   core_budget_chars=core_budget_chars)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> "LearningHarness":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def learn_candidate(self, candidate: dict, *, passed: bool | None,
                        valid_refs: set[str], run_id: str = "sdk-run",
                        task_type: str = "", goal: str = "") -> list[dict]:
        """提交一条学习候选, 返回合同处置(自动发布试用/合并支持/自动拒绝)。"""
        if not isinstance(candidate, dict) or not candidate.get("title"):
            raise LearningHarnessError("candidate 必须是含 title 的 dict")
        if not valid_refs:
            raise LearningHarnessError("valid_refs 不能为空: 证据引用必须可校验")
        service = ProposalService(
            self.proposals, self.memory, valid_refs=valid_refs,
            registered_tools=self.registered_tools, learning_mode="contract",
            governance=self.governance)
        return service.submit(
            {"observations": [], "proposals": [candidate]}, run_id,
            context={"passed": passed, "outcome": "verified_success" if passed else "",
                     "task_type": task_type, "namespace": self.namespace,
                     "goal": goal})

    def learn_skill_from_trajectory(self, *, title: str, goal: str,
                                    tool_calls: list[dict], passed: bool | None,
                                    valid_refs: set[str],
                                    evidence_refs: list[str],
                                    task_type: str = "",
                                    acceptance: dict | None = None,
                                    run_id: str = "sdk-run") -> list[dict]:
        """从成功轨迹沉淀程序性技能(仍受合同治理)。"""
        cand = skill_candidate_from_trajectory(
            title=title, goal=goal, tool_calls=tool_calls, task_type=task_type,
            evidence_refs=evidence_refs, acceptance=acceptance,
            namespace=self.namespace)
        if cand is None:
            return [{"status": "rejected", "title": title,
                     "reason": "轨迹无成功工具步骤或无证据, 不沉淀技能",
                     "reason_codes": ["CONTRACT_EVIDENCE_INVALID"]}]
        return self.learn_candidate(cand, passed=passed, valid_refs=valid_refs,
                                    run_id=run_id, task_type=task_type)

    def search(self, goal: str, task_type: str | None = None,
               budget_chars: int = 3000) -> dict:
        """混合检索(相关性+BM25+时近+效用), 命名空间隔离, 分级压缩注入。"""
        return self.retriever.retrieve(goal, task_type, budget_chars,
                                       namespace=self.namespace)

    def decisions(self, limit: int = 50) -> list[dict]:
        """合同决定查询: 每条候选的状态、原因码与关系。"""
        out = []
        for p in self.proposals.list()[:limit]:
            contract = (p.get("validation") or {}).get("contract") or {}
            out.append({"id": p["id"], "title": (p.get("payload") or {}).get("title", ""),
                        "status": p["status"],
                        "reason_codes": contract.get("reason_codes", []),
                        "detail": contract.get("detail", ""),
                        "relations": (p.get("validation") or {}).get("relations", [])})
        return out

    def health(self) -> dict:
        """学习健康指标(准入率/拒绝原因/晋级回滚/效用分布)。"""
        approvals = []
        for p in self.proposals.list():
            approvals.extend(self.approvals.all_for(p["id"]))
        for m in self.memory.list_items():
            approvals.extend(self.approvals.all_for(m["id"]))
        return health_metrics(self.proposals.list(), self.memory.list_items(),
                              approvals)

    def longitudinal(self, runs: list[dict], bucket_size: int = 5) -> dict:
        return longitudinal_report(runs, bucket_size=bucket_size)

    def longitudinal_curve(self, rounds, **kwargs) -> dict:
        """纵向学习曲线指标(M2): sample efficiency / 遗忘率 / 负迁移率。
        rounds 形状见 evaluation.longitudinal.compute_longitudinal。"""
        from .evaluation.longitudinal import compute_longitudinal
        return compute_longitudinal(rounds, **kwargs)

    def forget(self, item_id: str, reason: str = "") -> dict:
        """主动遗忘: 显式失效(停止注入, 可审计, restore 可恢复)。"""
        return self.governance.forget_memory(item_id, reason, actor="sdk")

    def restore(self, item_id: str) -> dict:
        return self.governance.restore_memory(item_id, actor="sdk")

    def abstract(self, supersede: bool = False) -> list[dict]:
        """合并抽象: 聚类归纳通用规则候选并经合同准入, 返回处置与关系。"""
        from .learning.abstraction import abstract_candidates
        results = []
        for group in abstract_candidates(self.memory.list_items(),
                                         supersede=supersede):
            cand = group["candidate"]
            out = self.learn_candidate(
                cand, passed=True, valid_refs=set(cand["evidence_refs"]),
                run_id="abstraction",
                task_type=(cand["scope"].get("task_types") or [""])[0])
            entry = {"title": cand["title"],
                     "status": out[0]["status"] if out else "rejected",
                     "member_ids": group["member_ids"],
                     "relations": group["relations"]}
            if supersede and entry["status"] == "monitored":
                for rel in group["relations"]:
                    if rel["relation"] == "supersedes":
                        self.memory.set_status(rel["target_id"], "superseded")
                        self.approvals.create(
                            "memory", rel["target_id"], "superseded",
                            "contract",
                            scope={"reason": "被归纳通用规则取代",
                                   "reason_code":
                                       "CONTRACT_ABSTRACTION_SUPERSEDES"})
            results.append(entry)
        return results

    def tune(self, current: dict | None = None) -> dict:
        """合同自调参建议(受限小步, 样本不足不调); 应用走 CLI tune --apply。"""
        from .governance.tuning import BOUNDS, propose_tuning
        cur = current or {k: getattr(self.governance, attr) for k, attr in [
            ("contract_trial_max_injections", "trial_max_injections"),
            ("contract_trial_ttl_days", "trial_ttl_days"),
            ("contract_promote_verified", "promote_verified"),
            ("contract_rollback_regressions", "rollback_regressions")]}
        return propose_tuning(self.health(), {k: cur[k] for k in BOUNDS})

    def distill(self, **kwargs) -> dict:
        """技能蒸馏: 成功轨迹 → procedure 候选 + 工具信用(仍走合同)。"""
        from .learning.distill import distill_skill
        result = distill_skill(namespace=self.namespace, **kwargs)
        if result["candidate"] is not None:
            result["disposition"] = self.learn_candidate(
                result["candidate"], passed=True,
                valid_refs=kwargs["valid_refs"],
                task_type=kwargs.get("task_type", ""))
        return result

    def credit_report(self) -> dict:
        from .learning.distill import credit_report
        return credit_report(self.memory.list_items())

    def dashboard(self) -> dict:
        """学习仪表盘: 学到什么/生效记忆/避免重复失败/token 趋势。"""
        from .evaluation.dashboard import build_dashboard, runs_with_tokens
        approvals = []
        for p in self.proposals.list():
            approvals.extend(self.approvals.all_for(p["id"]))
        for m in self.memory.list_items():
            approvals.extend(self.approvals.all_for(m["id"]))
        return build_dashboard(self.proposals.list(),
                               self.memory.list_items(), approvals,
                               runs_with_tokens(self.db))

    def skills(self) -> list[dict]:
        return skill_stats(self.memory.list_items())

    def curriculum(self, max_tasks: int = 8) -> dict:
        """从失败模式自动生成带确定性验收的练习课程(不证明收益)。"""
        runs = []
        try:
            runs = [dict(r) for r in self.db.query(
                "SELECT status, end_reason FROM runs ORDER BY started_at DESC LIMIT 100")]
        except Exception:
            runs = []
        return generate_curriculum(self.proposals.list(),
                                   self.memory.list_items(), runs,
                                   max_tasks=max_tasks)


__all__ = ["LearningHarness", "LearningHarnessError"]

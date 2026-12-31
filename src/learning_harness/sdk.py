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

import hashlib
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
    health / longitudinal / skills / curriculum / export_conventions /
    import_conventions / close, 支持上下文管理器。
    """

    api_version = "1"

    def __init__(self, data_dir: str = "./data", namespace: str = "default",
                 registered_tools: list[str] | None = None,
                 contract_cfg: dict | None = None,
                 min_relevance: float = 0.45, top_k: int = 5,
                 embedding_mode: str = "hash",
                 embedding_model: str = "BAAI/bge-m3",
                 embedding_base_url: str = "https://api.siliconflow.cn/v1",
                 embedding_timeout_s: float = 10.0,
                 core_budget_chars: int = 1000):
        if not str(data_dir).strip():
            raise LearningHarnessError("data_dir 不能为空")
        if isinstance(min_relevance, bool) or not isinstance(
                min_relevance, (int, float)) or not 0.0 <= min_relevance <= 1.0:
            raise LearningHarnessError("min_relevance 必须在 0~1 之间")
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            raise LearningHarnessError("top_k 必须是 >= 1 的整数")
        if (isinstance(embedding_timeout_s, bool)
                or not isinstance(embedding_timeout_s, (int, float))
                or not 0 < embedding_timeout_s <= 600):
            raise LearningHarnessError("embedding_timeout_s 必须在 0~600 秒之间")
        if (isinstance(core_budget_chars, bool)
                or not isinstance(core_budget_chars, int)
                or core_budget_chars < 0):
            raise LearningHarnessError("core_budget_chars 必须是非负整数")
        if any(ord(c) < 32 or ord(c) == 127 for c in str(namespace or "")):
            raise LearningHarnessError("namespace 不能含控制字符")
        if os.path.lexists(data_dir) and not os.path.isdir(data_dir):
            raise LearningHarnessError(f"data_dir 不是文件夹: {data_dir}")
        if embedding_mode not in ("hash", "semantic", "siliconflow",
                                  "cloudflare", "remote", "off"):
            raise LearningHarnessError(
                "embedding_mode 必须是 'hash'、'semantic'、'siliconflow' 或 'off'")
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
                                   embedding_model=embedding_model,
                                   embedding_base_url=embedding_base_url,
                                   embedding_timeout_s=embedding_timeout_s,
                                   core_budget_chars=core_budget_chars)

    _closed = False

    def _ensure_open(self) -> None:
        if self._closed:
            raise LearningHarnessError("这个 LearningHarness 已经 close() 了, 重新构造一个再用")

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self.db.close()

    def __enter__(self) -> "LearningHarness":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def learn_candidate(self, candidate: dict, *, passed: bool | None,
                        valid_refs: set[str], run_id: str = "sdk-run",
                        task_type: str = "", goal: str = "") -> list[dict]:
        """提交一条学习候选, 返回合同处置(自动发布试用/合并支持/自动拒绝)。"""
        self._ensure_open()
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
        self._ensure_open()
        if not isinstance(goal, str):
            raise LearningHarnessError("goal 必须是字符串")
        if (isinstance(budget_chars, bool)
                or not isinstance(budget_chars, int) or budget_chars < 0):
            raise LearningHarnessError("budget_chars 必须是非负整数")
        return self.retriever.retrieve(goal, task_type, budget_chars,
                                       namespace=self.namespace)

    def decisions(self, limit: int = 50) -> list[dict]:
        """合同决定查询: 每条候选的状态、原因码与关系。"""
        self._ensure_open()
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise LearningHarnessError("limit 必须是非负整数")
        out = []
        for p in self.proposals.list()[:min(limit, 10000)]:
            contract = (p.get("validation") or {}).get("contract") or {}
            out.append({"id": p["id"], "title": (p.get("payload") or {}).get("title", ""),
                        "status": p["status"],
                        "reason_codes": contract.get("reason_codes", []),
                        "detail": contract.get("detail", ""),
                        "relations": (p.get("validation") or {}).get("relations", [])})
        return out

    def continual_report(self, events: list[dict] | None = None) -> dict:
        """持续学习测评: 记住率/泛化率/间隔保持率分开报(借 Continual 流测评)。

        events 每项 kind=seen|unseen, ok, gap; 缺省空则各率 None, 不编造。
        """
        from .learning.continual import stream_score
        return stream_score(events or [])

    def research_mechanisms(self, playbook: list[dict] | None = None,
                            deltas: list[dict] | None = None,
                            candidates: list[dict] | None = None) -> dict:
        """新研究机制: ACE playbook delta 合并 + GEPA Pareto 前沿。

        纯计算预览, 生效仍经学习合同/配对对照, 不直接改记忆。
        """
        from .learning.research_mechanisms import (pareto_frontier,
                                                   playbook_apply)
        return {"playbook": playbook_apply(playbook or [], deltas or []),
                "pareto_frontier": pareto_frontier(candidates or [])}

    def meta_status(self) -> dict:
        """元策略现状: 现行参数 + 设计档案演进(ALMA 融合, 0.16.0)。"""
        from .learning.meta_strategy import (DEFAULT_STRATEGY, MetaArchive,
                                             archive_path)
        archive = MetaArchive(archive_path(self.data_dir))
        adopted = archive.last_adopted()
        return {"strategy": (adopted or {}).get("params") or dict(DEFAULT_STRATEGY),
                "evolution": archive.evolution()}

    def meta_optimize(self, tasks: list[dict] | None = None,
                      model_suggestion: dict | None = None) -> dict:
        """跑一轮元策略闭环: 归因→候选→配对对照→胜出才采纳并入档。
        无对照胜出不改现行策略; 采纳结果写入档案, 下次构造 SDK 时生效
        需调用方把 effective 传回检索参数。"""
        from .core.config import HarnessConfig
        from .learning.meta_strategy import (MetaArchive, archive_path,
                                             run_meta_cycle)
        cfg = HarnessConfig(memory_namespace=self.namespace)
        adopted = MetaArchive(archive_path(self.data_dir)).last_adopted()
        if adopted:
            cfg.memory_strategy = adopted.get("params") or {}
        result = run_meta_cycle(
            cfg, self.memory.list_items(), health=self.health(),
            tasks=tasks, model_suggestion=model_suggestion,
            archive=MetaArchive(archive_path(self.data_dir)))
        if result["decision"]["action"] == "adopt":
            eff = result["effective"]
            self.retriever.min_relevance = eff["min_relevance"]
            self.retriever.top_k = eff["top_k"]
            self.retriever.type_priority_scale = eff["type_priority_scale"]
            self.retriever.relevance_weight = eff["relevance_weight"]
            self.retriever.utility_weight = eff["utility_weight"]
        return result

    def prompt_status(self) -> dict:
        """提示模板现状(C): 生效版 + 版本演进(ACE 式上下文进化)。"""
        from .learning.context_evolution import PromptArchive, archive_path
        archive = PromptArchive(archive_path(self.data_dir))
        active = archive.active()
        return {"active_version": active.get("version"),
                "active_id": active.get("id"),
                "guidance": archive.active_guidance(),
                "evolution": archive.evolution()}

    def prompt_optimize(self, candidate_guidance: str | None = None,
                        signals: dict | None = None,
                        model_suggestion: dict | None = None,
                        tasks: list[dict] | None = None,
                        runner=None) -> dict:
        """跑一轮提示进化闭环: 候选→安全校验→配对对照→胜出才生效。

        runner(guidance, task) 真实执行一次并返回结果 dict; 无 tasks/
        runner 即无对照, 候选只存档不生效。"""
        from .learning.context_evolution import (PromptArchive,
                                                 archive_path,
                                                 run_prompt_cycle)
        return run_prompt_cycle(
            PromptArchive(archive_path(self.data_dir)),
            candidate_guidance=candidate_guidance, signals=signals,
            model_suggestion=model_suggestion, tasks=tasks, runner=runner,
            source="sdk")

    def prompt_rollback(self) -> dict:
        """回滚提示模板到上一版不同指导(新建版本, 历史保留)。"""
        from .learning.context_evolution import PromptArchive, archive_path
        archive = PromptArchive(archive_path(self.data_dir))
        try:
            entry = archive.rollback()
        except ValueError as e:
            raise LearningHarnessError(str(e)) from e
        return {"rolled_back": True, "archive_entry": entry,
                "guidance": archive.active_guidance()}

    # ── 受控自改(E): 策略+提示统一档案进化 ──
    def evolve_status(self) -> dict:
        """统一进化档案现状: 现行基因组 + 家谱(E, DGM/ALMA 扩展)。"""
        from .core.config import HarnessConfig
        from .learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 current_genome)
        from .learning.context_evolution import PromptArchive
        from .learning.context_evolution import archive_path as prompt_path
        from .learning.meta_strategy import MetaArchive
        from .learning.meta_strategy import archive_path as meta_path
        cfg = HarnessConfig(memory_namespace=self.namespace)
        adopted = MetaArchive(meta_path(self.data_dir)).last_adopted()
        if adopted:
            cfg.memory_strategy = adopted.get("params") or {}
        archive = EvolutionArchive(archive_path(self.data_dir))
        return {"genome": current_genome(
                    cfg, PromptArchive(prompt_path(self.data_dir))),
                "lineage": archive.lineage()}

    def evolve_run(self, *, prompt_tasks: list[dict] | None = None,
                   prompt_runner=None, retrieval_tasks: list[dict] | None = None,
                   model_suggestion: dict | None = None,
                   prompt_signals: dict | None = None,
                   variants: int = 3, seed: int | None = None) -> dict:
        """跑一轮受控自改: 采样父代→变异→配对对照→胜出才采纳。

        只调策略参数与提示指导段, 永不执行模型生成代码; 改了哪一维
        必须在哪一维对照胜出, 未对照不搭车生效。采纳后本实例检索
        参数同步更新; 配置持久化由调用方(CLI/API)负责。"""
        from .core.config import HarnessConfig
        from .learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 run_evolution_cycle)
        from .learning.context_evolution import PromptArchive
        from .learning.context_evolution import archive_path as prompt_path
        from .learning.meta_strategy import MetaArchive
        from .learning.meta_strategy import archive_path as meta_path
        cfg = HarnessConfig(memory_namespace=self.namespace)
        adopted = MetaArchive(meta_path(self.data_dir)).last_adopted()
        if adopted:
            cfg.memory_strategy = adopted.get("params") or {}
        result = run_evolution_cycle(
            cfg, EvolutionArchive(archive_path(self.data_dir)),
            memories=self.memory.list_items(), health=self.health(),
            prompt_signals=prompt_signals,
            retrieval_tasks=retrieval_tasks, prompt_tasks=prompt_tasks,
            prompt_runner=prompt_runner, model_suggestion=model_suggestion,
            prompt_archive=PromptArchive(prompt_path(self.data_dir)),
            variants=variants, seed=seed)
        if result["decision"]["action"] == "adopt":
            eff = result["effective"]["params"]
            self.retriever.min_relevance = eff["min_relevance"]
            self.retriever.top_k = eff["top_k"]
            self.retriever.type_priority_scale = eff["type_priority_scale"]
            self.retriever.relevance_weight = eff["relevance_weight"]
            self.retriever.utility_weight = eff["utility_weight"]
        result["config"] = cfg
        return result

    def evolve_rollback(self) -> dict:
        """回滚统一基因组到上一代生效版(参数+指导一起退, 历史保留)。"""
        from .core.config import HarnessConfig
        from .learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 rollback_evolution)
        from .learning.context_evolution import PromptArchive
        from .learning.context_evolution import archive_path as prompt_path
        cfg = HarnessConfig(memory_namespace=self.namespace)
        try:
            result = rollback_evolution(
                cfg, EvolutionArchive(archive_path(self.data_dir)),
                prompt_archive=PromptArchive(prompt_path(self.data_dir)))
        except ValueError as e:
            raise LearningHarnessError(str(e)) from e
        result["config"] = cfg
        return result

    # ── 记忆补强(F): dreaming / 文档导入 / 嵌入状态 ──
    def embedding_status(self, probe: bool = False) -> dict:
        """嵌入通道状态: 配置模式/实际生效/回退原因(人话 hint)。"""
        from .memory.embedding import embedding_status
        return embedding_status(self.retriever.embedding_mode, probe=probe)

    def dream_status(self) -> dict:
        """空闲巩固状态: 上次整理时间与最近一轮摘要。"""
        from .memory.dreaming import DreamState, dreaming_path
        return DreamState(dreaming_path(self.data_dir)).status()

    def dream(self, publish: bool = True, trigger: str = "manual") -> dict:
        """跑一轮空闲巩固: 图提取+合并抽象候选经合同准入。

        证据不足只预览; 低效用记忆只报告不处置。publish=False
        只看候选不提交。"""
        from .learning.experience_graph import ExperienceGraph
        from .memory.dreaming import DreamState, dreaming_path, run_dreaming
        graph = ExperienceGraph(self.db, namespace=self.namespace)
        graph.sync_from_db()
        graph_candidates = graph.extract_candidates()

        def submit(candidate):
            return self.learn_candidate(
                candidate, passed=True,
                valid_refs=set(candidate.get("evidence_refs") or []),
                run_id="dreaming",
                task_type=(candidate["scope"].get("task_types") or [""])[0]
                if isinstance(candidate.get("scope"), dict) else "")

        result = run_dreaming(
            memories=[m for m in self.memory.list_items()
                      if str((m.get("scope") or {}).get("namespace")
                             or "default") == self.namespace],
            submit=submit, graph_candidates=graph_candidates,
            state=DreamState(dreaming_path(self.data_dir)),
            trigger=trigger, publish=publish)
        if publish:
            graph.sync_from_db()
        return result

    def _submit_user_confirmed(self, candidate: dict, run_id: str) -> list[dict]:
        """用户显式确认导入的候选提交(惯例库/文档共用): 仍过合同,
        只进 E1 试用, 不继承已验证效力。"""
        refs = set(candidate.get("evidence_refs") or [])
        service = ProposalService(
            self.proposals, self.memory, valid_refs=refs,
            registered_tools=self.registered_tools,
            learning_mode="contract", governance=self.governance)
        return service.submit(
            {"observations": [], "proposals": [candidate]}, run_id,
            context={"passed": None, "outcome": "user_confirmed",
                     "namespace": self.namespace})

    def import_document(self, name: str, text: str,
                        publish: bool = True) -> dict:
        """导入 md/txt 文档: 切分脱敏→合同准入→经验图(document 节点)。

        publish=False 只预览切分候选。文档内容不等于已验证事实:
        准入后只是 E1 试用记忆。"""
        from .learning.experience_graph import ExperienceGraph
        from .memory.document_import import import_document
        graph = ExperienceGraph(self.db, namespace=self.namespace)
        try:
            return import_document(
                graph,
                lambda cand: self._submit_user_confirmed(
                    cand, "document-import"),
                name=name, text=text, publish=publish)
        except ValueError as e:
            raise LearningHarnessError(str(e)) from e

    def import_document_file(self, path: str,
                             publish: bool = True) -> dict:
        """从文件导入文档(只收 .md/.markdown/.txt, UTF-8 容错读)。"""
        from .memory.document_import import ALLOWED_SUFFIXES
        suffix = os.path.splitext(str(path))[1].lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise LearningHarnessError(
                f"只支持导入 {'/'.join(ALLOWED_SUFFIXES)} 文档, 收到: {path}")
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as fh:
                text = fh.read()
        except OSError as e:
            raise LearningHarnessError(f"文档读不了: {e}") from e
        return self.import_document(os.path.basename(str(path)), text,
                                    publish=publish)

    def graph_report(self, sync: bool = True) -> dict:
        """经验图概览(D): 节点/边计数 + 最近关系。"""
        from .learning.experience_graph import ExperienceGraph
        graph = ExperienceGraph(self.db, namespace=self.namespace)
        if sync:
            graph.sync_from_db()
        return graph.report()

    def graph_search(self, goal: str, task_type: str | None = None,
                     hops: int = 2, limit: int = 8) -> dict:
        """图检索: 关键词种子 + 一跳/两跳关系扩展。"""
        from .learning.experience_graph import ExperienceGraph
        graph = ExperienceGraph(self.db, namespace=self.namespace)
        graph.sync_from_db()
        return graph.search(goal, task_type, hops=hops, limit=limit)

    def graph_extract(self, model_suggestion: dict | None = None,
                      publish: bool = True) -> list[dict]:
        """跨任务经验提取(D): 证据达标的候选经合同准入, 其余只预览。

        publish=False 只看候选不发布; 证据不足/冲突簇永远不发布。"""
        from .learning.experience_graph import ExperienceGraph
        graph = ExperienceGraph(self.db, namespace=self.namespace)
        graph.sync_from_db()
        out = []
        for entry in graph.extract_candidates(
                model_suggestion=model_suggestion):
            result = {**entry, "disposition": None}
            if publish and entry["sufficient"]:
                cand = entry["candidate"]
                result["disposition"] = self.learn_candidate(
                    cand, passed=True,
                    valid_refs=set(cand["evidence_refs"]),
                    run_id="experience-graph",
                    task_type=(cand["scope"].get("task_types") or [""])[0]
                    if isinstance(cand.get("scope"), dict) else "")
                graph.sync_from_db()
            out.append(result)
        return out

    def health(self) -> dict:
        """学习健康指标(准入率/拒绝原因/晋级回滚/效用分布)。"""
        self._ensure_open()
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
                        self.memory.mark_superseded(rel["target_id"], out[0]["memory_item_id"])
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

    def memory_index(self, capacity: int = 50) -> dict:
        """私有索引按有用程度排序: 常用旧主题不因变旧被挤出。"""
        from .memory.usefulness import rank_private_index
        return rank_private_index(self.memory.list_items(), capacity)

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


    def teach_convention(self, text: str, *, acceptance: list | None = None,
                         scope_keywords: list | None = None) -> dict:
        """教一次即合同: 口述惯例 → 带验收/退出条款的候选, 过合同进试用。

        验收未给定时确定性反推(标记/分隔符/千分位/日期/文件名);
        反推不出时 clauses.needs_acceptance=True 诚实标注。"""
        from .learning.teach_once import (build_contract_candidate,
                                          clause_completeness)
        candidate = build_contract_candidate(
            text, acceptance=acceptance, scope_keywords=scope_keywords)
        results = self._submit_user_confirmed(candidate, "teach-once")
        return {"candidate": candidate,
                "completeness": clause_completeness(candidate),
                "results": results}

    # ── 团队惯例库导入/导出 ──
    def export_conventions(self) -> dict:
        """导出本命名空间的团队惯例库(可注入的 convention 记忆, 脱敏)。

        只导出惯例本身(title/content/scope), 不导出证据等级的效力:
        导入方一律从 E1 试用重新开始, 不跨机器继承「已证明」。
        """
        from .memory.typing import canonical_type
        from .persistence.export import redact
        items = []
        for m in self.memory.list_items():
            if m.get("status") not in ("active", "monitored"):
                continue
            if canonical_type(item=m) != "convention":
                continue
            if str((m.get("scope") or {}).get("namespace") or "default") != self.namespace:
                continue
            content = m.get("content") or {}
            items.append(redact({
                "title": m.get("title", ""),
                "content": content.get("content", ""),
                "type": "convention",
                "scope": {k: v for k, v in (m.get("scope") or {}).items()
                          if k != "namespace"},
                "source_status": m.get("status"),
                "source_evidence_level": content.get("evidence_level", "E1"),
            }))
        # 惯例包移交信任重验: 包带完整性校验和与信任政策声明;
        # 导入方校验和对不上整包拒绝, 证据等级不迁移(见 import)。
        import json as _json
        checksum = hashlib.sha256(_json.dumps(
            items, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return {"schema_version": 1, "kind": "learning-harness/conventions",
                "namespace": self.namespace, "items": items,
                "checksum": checksum,
                "trust_policy": "import_as_trial_reverify"}

    def import_conventions(self, data: dict, *, confirm: bool = False) -> dict:
        """导入团队惯例库。confirm=False 只校验不发布(dry-run)。

        confirm=True 是用户显式确认动作: 每条惯例仍走自动学习合同
        (投毒/高风险/宽范围照常拒绝), 准入后只是 E1 试用记忆,
        靠后续已验证成功晋级 —— 导入不继承导出方的证据等级。
        """
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise LearningHarnessError(
                "惯例库格式不对: 需要 {items: [{title, content, scope}, ...]}")
        # 完整性: 带 checksum 的包先验校验和, 被改过整包拒绝(fail-closed);
        # 无 checksum 的旧包照常导入(兼容), 但仍只进试用重验。
        if data.get("checksum"):
            import json as _json
            actual = hashlib.sha256(_json.dumps(
                data["items"], ensure_ascii=False, sort_keys=True
            ).encode("utf-8")).hexdigest()
            if actual != str(data["checksum"]):
                raise LearningHarnessError(
                    "惯例包校验和对不上, 内容可能被改过, 整包拒绝导入")
        results = []
        seen_titles: set[str] = set()
        for item in data["items"]:
            if not isinstance(item, dict) or not str(item.get("title") or "").strip():
                results.append({"status": "rejected", "title": "",
                                "reason": "条目缺少 title",
                                "reason_codes": ["CONTRACT_EVIDENCE_INVALID"]})
                continue
            title = str(item["title"]).strip()
            dedupe_key = title.lower()
            if dedupe_key in seen_titles:
                results.append({"status": "duplicate_in_pack", "title": title,
                                "reason": "包内同名重复, 只导入第一条"})
                continue
            seen_titles.add(dedupe_key)
            if not confirm:
                results.append({"status": "dry_run", "title": title,
                                "reason": "未确认导入(--confirm), 未发布任何记忆"})
                continue
            ref = "import:" + hashlib.sha256(
                f"{title}\n{item.get('content', '')}".encode("utf-8")).hexdigest()[:12]
            candidate = {
                "type": "convention", "title": title,
                "content": str(item.get("content") or ""),
                "scope": dict(item.get("scope") or {}),
                "evidence_refs": [ref], "evidence_level": "E1",
            }
            service = ProposalService(
                self.proposals, self.memory, valid_refs={ref},
                registered_tools=self.registered_tools,
                learning_mode="contract", governance=self.governance)
            out = service.submit(
                {"observations": [], "proposals": [candidate]},
                run_id="conventions-import",
                context={"passed": None, "outcome": "user_confirmed",
                         "namespace": self.namespace})
            results.extend(out)
        return {"confirmed": bool(confirm), "total": len(data["items"]),
                "results": results}

    def skills(self) -> list[dict]:
        return skill_stats(self.memory.list_items(),
                           self.memory.skill_records())

    def memory_timeline(self, item_id: str) -> dict | None:
        """时序图谱(A): 一条记忆的生效/版本/取代/失效演变时间线。"""
        return self.memory.timeline(item_id)

    def skill_evolution(self) -> dict:
        """技能进化(B): 版本谱系/分层演示教训/强度保留率/弱技能。"""
        from .learning.skill_evolution import evolution_report
        return evolution_report(self.memory.list_items(),
                                self.memory.skill_records())

    def repair_skill(self, skill_id: str, held_out_run_ids: list[str],
                     min_samples: int = 3) -> dict:
        """弱技能修复: 留出验证过门槛才保留新版, 且仍走合同准入。

        held_out_run_ids 必须是本库里已有确定性验收结论的运行
        (evaluations 表), 不接受调用方自报通过; 任一运行无结论/
        未验证 → 整批不可判, 不发布, 父版保持不变。"""
        from .governance import contract as contract_mod
        from .learning.skill_evolution import held_out_gate, repair_candidate
        item = self.memory.get(skill_id)
        if not item:
            raise LearningHarnessError(f"技能不存在: {skill_id}")
        lessons = [r["payload"] for r in
                   self.memory.skill_records(skill_id, kind="lesson")]
        refs = [f"held_out:{rid}" for rid in held_out_run_ids or []]
        candidate = repair_candidate(item, lessons, evidence_refs=refs)
        if candidate is None:
            return {"kept": False, "reason": "该记忆不是带步骤的技能, 无修复候选",
                    "reason_codes": [contract_mod.SKILL_HELD_OUT_FAILED]}
        results = []
        for rid in held_out_run_ids or []:
            rows = self.db.query(
                "SELECT result_json FROM evaluations WHERE run_id=? "
                "ORDER BY rowid DESC LIMIT 1", (rid,))
            passed = None
            if rows:
                import json as _json
                try:
                    passed = _json.loads(rows[0][0] or "{}").get("passed")
                except ValueError:
                    passed = None
            results.append({"run_id": rid, "passed": passed})
        gate = held_out_gate(item, results, min_samples=min_samples)
        if not gate["kept"]:
            self.approvals.create(
                "memory", skill_id, "skill_repair_rejected", "contract",
                scope={"reason": gate["reason"],
                       "reason_code": contract_mod.SKILL_HELD_OUT_FAILED,
                       "held_out": gate})
            return {"kept": False, "candidate": candidate, "gate": gate,
                    "reason_codes": [contract_mod.SKILL_HELD_OUT_FAILED]}
        out = self.learn_candidate(
            candidate, passed=True, valid_refs=set(refs),
            run_id="skill-repair-held-out")
        entry = out[0] if out else {}
        if entry.get("status") != "monitored":
            return {"kept": False, "candidate": candidate, "gate": gate,
                    "disposition": entry,
                    "reason": "留出验证通过但合同未准入, 父版保持不变"}
        new_id = entry["memory_item_id"]
        marked = self.memory.mark_superseded(skill_id, new_id)
        self.approvals.create(
            "memory", skill_id, "superseded", "contract",
            scope={"reason": "技能修复版留出验证通过并经合同准入, 取代父版",
                   "by_memory_item_id": new_id,
                   "valid_until": marked.get("valid_until"),
                   "reason_code": contract_mod.SKILL_HELD_OUT_PASSED,
                   "held_out": gate})
        return {"kept": True, "candidate": candidate, "gate": gate,
                "memory_item_id": new_id, "disposition": entry,
                "reason_codes": [contract_mod.SKILL_HELD_OUT_PASSED]}

    def transfer(self, rule_text: str = "") -> dict:
        """中/远迁移工具箱: 概念图/跨字段验证/反事实/元学习模式。"""
        from .learning.transfer import (build_concept_graph,
                                        counterfactual_tasks,
                                        cross_field_validation, rule_schema)
        items = self.memory.list_items()
        return {"concept_graph": build_concept_graph(items),
                "cross_field": cross_field_validation(rule_text, []) if rule_text else None,
                "counterfactual": counterfactual_tasks(rule_text) if rule_text else [],
                "rule_schema": rule_schema(rule_text) if rule_text else None}

    def understand(self, rule_text: str = "") -> dict:
        """理解层: 因果结构/自考题/概念重构/主动求知探索。"""
        from .learning.understanding import understand_report
        return understand_report(rule_text, self.memory.list_items())

    def general(self, rule_text: str = "") -> dict:
        """通用学习: 五类学习域覆盖/跨类型迁移任务/长期保留计划。"""
        from .learning.general import general_report
        return general_report(rule_text, self.memory.list_items())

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

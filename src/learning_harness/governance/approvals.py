# -*- coding: utf-8 -*-
"""approvals — 学习发布与生命周期治理(GOV-001~009, v0.6 自动学习合同)。

默认路径不再等待人工审批: 候选通过自动学习合同(governance.contract)后以
试用状态(monitored)发布, 有注入上限与 TTL; 达到已验证成功门槛自动晋级为
active 并提升证据等级, 回归超标或 benchmark 判定退化时自动回滚/退役。
approve/reject/revoke/rollback/retire/promote 保留为可选的人工干预与紧急撤销,
每个操作都写审计记录(approvals 表, 含 actor 与机器可读 reason_codes)。
"""
from __future__ import annotations

import datetime

from ..core import errors
from ..core.enums import ProposalStatus
from . import contract as contract_mod

APPROVABLE = {ProposalStatus.VALIDATED.value, ProposalStatus.PENDING_REVIEW.value}
INJECTABLE = ("active", "monitored")


class GovernanceService:
    def __init__(self, proposals, memory, approvals, contract_cfg: dict | None = None):
        self.proposals = proposals
        self.memory = memory
        self.approvals = approvals
        cfg = contract_cfg or {}
        self.trial_max_injections = int(cfg.get("contract_trial_max_injections", 5))
        self.trial_ttl_days = int(cfg.get("contract_trial_ttl_days", 30))
        self.promote_verified = int(cfg.get("contract_promote_verified", 3))
        self.rollback_regressions = int(cfg.get("contract_rollback_regressions", 2))

    def exit_speed(self, item: dict) -> dict:
        """学错退出速度: 这条记忆再回归几次会被自动回滚(可审计口径)。

        与 lifecycle_after_outcome 同一判定: regressions>=阈值且
        >verified, 或 regressions>=阈值+1。返回还差几次纯回归退出。"""
        verified = int(item.get("verified_outcomes") or 0)
        regressions = int(item.get("regression_count") or 0)
        need = None
        for extra in range(0, 20):
            r = regressions + extra
            if (r >= self.rollback_regressions and r > verified) \
                    or r >= self.rollback_regressions + 1:
                need = extra
                break
        return {"verified": verified, "regressions": regressions,
                "regressions_to_exit": need,
                "already_exitable": need == 0}

    # ── 发布 / 拒绝 ──
    def approve(self, pid: str, actor: str = "user", note: str = "",
                decision: dict | None = None, trial: bool = False) -> dict:
        """发布候选为记忆。actor="contract" 且 trial=True 时进入试用期(monitored);
        人工 approve 直接发布为 active(兼容旧流程)。重复批准幂等。"""
        prop = self.proposals.get(pid)
        if not prop:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"提案不存在: {pid}")
        if prop["status"] == ProposalStatus.APPROVED.value:  # GOV-009 幂等
            return {"proposal_id": pid, "idempotent": True,
                    "approval_id": prop["validation"].get("approval_id", ""),
                    "memory_item_id": prop["validation"].get("memory_item_id", "")}
        if prop["status"] not in APPROVABLE:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"提案状态为 {prop['status']}, 不可审批(需先通过证据校验)")
        scope = {"note": note}
        if decision:
            scope["contract"] = {k: decision.get(k) for k in
                                 ("action", "reason_codes", "risk", "detail",
                                  "memory_type", "weak_injection")}
        aid = self.approvals.create("proposal", pid, "approved", actor, scope=scope)
        item_id = self._activate(prop, aid, actor, decision=decision, trial=trial)
        self.proposals.set_status(pid, ProposalStatus.APPROVED.value,
                                  {**prop["validation"], "approval_id": aid,
                                   "memory_item_id": item_id, "actor": actor,
                                   **({"contract": scope.get("contract")} if decision else {}),
                                   **({"source": actor, "note": note} if actor != "user" else {})})
        return {"proposal_id": pid, "idempotent": False, "approval_id": aid,
                "memory_item_id": item_id,
                "memory_status": "monitored" if trial else "active"}

    def auto_reject(self, pid: str, decision: dict) -> dict:
        """合同自动拒绝: 不进入任何待审队列, 审计记录带原因码。"""
        prop = self.proposals.get(pid)
        if not prop:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"提案不存在: {pid}")
        self.approvals.create("proposal", pid, "rejected", "contract",
                              scope={"contract": {k: decision.get(k) for k in
                                                  ("action", "reason_codes", "risk", "detail")},
                                     "reason": decision.get("detail", "")})
        self.proposals.set_status(pid, ProposalStatus.REJECTED.value,
                                  {**prop["validation"], "contract": decision,
                                   "reject_reason": decision.get("detail", "")})
        return {"proposal_id": pid, "rejected": True,
                "reason_codes": decision.get("reason_codes", [])}

    def reject(self, pid: str, reason: str = "", actor: str = "user") -> dict:
        prop = self.proposals.get(pid)
        if not prop:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"提案不存在: {pid}")
        if prop["status"] not in APPROVABLE | {ProposalStatus.REJECTED.value}:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"提案状态为 {prop['status']}, 不可拒绝")
        self.approvals.create("proposal", pid, "rejected", actor, scope={"reason": reason})
        self.proposals.set_status(pid, ProposalStatus.REJECTED.value,
                                  {**prop["validation"], "reject_reason": reason})
        return {"proposal_id": pid, "rejected": True, "reason": reason}

    def revoke_proposal(self, pid: str, reason: str = "", actor: str = "user") -> dict:
        """GOV-007: 撤销一次发布 → 对应知识立刻停止注入, 并保留历史版本。"""
        prop = self.proposals.get(pid)
        if not prop or prop["status"] != ProposalStatus.APPROVED.value:
            raise errors.PROPOSAL_EVIDENCE_INVALID("只有已批准的提案可以撤销")
        item_id = prop["validation"].get("memory_item_id", "")
        self.approvals.create("proposal", pid, "revoked", actor, scope={"reason": reason})
        if item_id and self.memory.get(item_id):
            self._new_version(item_id, {"revoked": True, "reason": reason,
                                        "revoked_by_approval_of": pid})
            self.memory.set_status(item_id, "rolled_back")
            self.memory.end_validity(item_id)
        self.proposals.set_status(pid, ProposalStatus.ROLLED_BACK.value,
                                  {**prop["validation"], "revoked_reason": reason})
        return {"proposal_id": pid, "revoked": True, "memory_item_id": item_id}

    # ── 知识生命周期(人工干预保留) ──
    def rollback_memory(self, item_id: str, reason: str, actor: str = "user",
                        reason_code: str = "") -> dict:
        """GOV-005: 回滚 = 生成新版本并把状态置为 rolled_back, 旧版本全部保留。"""
        item = self.memory.get(item_id)
        if not item:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"记忆不存在: {item_id}")
        if item["status"] not in INJECTABLE:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"状态为 {item['status']} 的记忆不可回滚")
        version = self._new_version(item_id, {"rolled_back": True, "reason": reason,
                                              "reason_code": reason_code,
                                              "rolled_back_from_version": self.memory.current_version(item_id)})
        self.memory.set_status(item_id, "rolled_back")
        self.memory.end_validity(item_id)
        self.approvals.create("memory", item_id, "rolled_back", actor,
                              scope={"reason": reason, "reason_code": reason_code})
        return {"memory_item_id": item_id, "rolled_back": True, "new_version": version}

    def retire_memory(self, item_id: str, reason: str = "", actor: str = "user",
                      reason_code: str = "") -> dict:
        """退役: 停止注入但保留内容。"""
        item = self.memory.get(item_id)
        if not item:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"找不到这条记忆: {item_id}, 用 learning-harness memory 查看现有记忆")
        if item["status"] not in INJECTABLE:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"这条记忆当前状态是 {item['status']}, 不需要退役: {item_id}")
        self.memory.set_status(item_id, "deprecated")
        self.memory.end_validity(item_id)
        self.approvals.create("memory", item_id, "deprecated", actor,
                              scope={"reason": reason, "reason_code": reason_code})
        return {"memory_item_id": item_id, "status": "deprecated"}

    # ── 主动遗忘(M4): 显式失效, 可审计, 可恢复 ──
    def forget_memory(self, item_id: str, reason: str = "",
                      actor: str = "user") -> dict:
        """显式失效: 状态 invalidated 立刻停止注入; 旧状态与原因写入
        新版本与审计, restore_memory 可恢复。不是删除。"""
        item = self.memory.get(item_id)
        if not item:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"找不到这条记忆: {item_id}, 用 learning-harness memory 查看现有记忆")
        if item["status"] not in INJECTABLE:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"这条记忆当前状态是 {item['status']}, 不需要失效: {item_id}")
        version = self._new_version(item_id, {
            "invalidated": True, "invalidated_reason": reason,
            "previous_status": item["status"]})
        self.memory.set_status(item_id, "invalidated")
        self.memory.end_validity(item_id)
        self.approvals.create(
            "memory", item_id, "invalidated", actor,
            scope={"reason": reason,
                   "reason_code": contract_mod.MEMORY_INVALIDATED,
                   "previous_status": item["status"]})
        return {"memory_item_id": item_id, "status": "invalidated",
                "previous_status": item["status"], "new_version": version}

    def restore_memory(self, item_id: str, actor: str = "user") -> dict:
        """恢复被失效的记忆到失效前状态(审计保留)。"""
        item = self.memory.get(item_id)
        if not item or item["status"] != "invalidated":
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"只有 invalidated 记忆可恢复: {item_id}")
        prev = (item.get("content") or {}).get("previous_status") or "active"
        if prev not in INJECTABLE:
            prev = "active"
        self._new_version(item_id, {"invalidated": False,
                                    "restored_to": prev})
        self.memory.set_status(item_id, prev)
        self.memory.set_validity(item_id, valid_until=None)
        self.approvals.create(
            "memory", item_id, "restored", actor,
            scope={"reason_code": contract_mod.MEMORY_RESTORED,
                   "restored_to": prev})
        return {"memory_item_id": item_id, "status": prev}

    def sweep_stale(self, decay_floor: float = 0.1) -> list[dict]:
        """主动遗忘清扫: 衰减到地板且从未验证成功的 active 记忆显式失效
        (可恢复); 有已验证成功的强证据记忆不自动失效。"""
        from ..memory.typing import decay_factor
        actions = []
        for item in self.memory.list_items(status="active"):
            if (item.get("verified_outcomes") or 0) > 0:
                continue
            if decay_factor(item) < decay_floor:
                self.forget_memory(
                    item["id"],
                    f"衰减因子低于 {decay_floor} 且无已验证成功, 主动遗忘",
                    actor="contract")
                actions.append({"memory_item_id": item["id"],
                                "action": "invalidated",
                                "reason_code": contract_mod.MEMORY_INVALIDATED})
        return actions

    def promote_evidence(self, item_id: str, level: str, evidence: dict,
                         actor: str = "user") -> dict:
        """证据等级只能升不能凭空来: E2 需 ≥3 个独立运行支持或已验证成功;
        E3/E4 需要对照实验编号。试用记忆晋级后转 active 并解除试用限制。"""
        if level not in ("E2", "E3", "E4"):
            raise errors.PROPOSAL_EVIDENCE_INVALID("只能提升到 E2 / E3 / E4")
        item = self.memory.get(item_id)
        if not item or item["status"] not in INJECTABLE:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"记忆不存在或非 active/monitored: {item_id}")
        rank = {"E0": 0, "E1": 1, "E2": 2, "E3": 3, "E4": 4}
        current = (item.get("content") or {}).get("evidence_level", "E1")
        if rank.get(level, 0) <= rank.get(current, 1):
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"证据等级只能升不能降/原地: 当前 {current}, 请求 {level}")
        support = max(len(item.get("support_runs", [])), item.get("verified_outcomes", 0) or 0)
        threshold = int((item.get("content") or {}).get("promote_verified")
                        or self.promote_verified)
        if level == "E2" and support < threshold:
            raise errors.PROPOSAL_EVIDENCE_INVALID(
                f"升到 E2 需要至少 {threshold} 个独立运行的支持")
        if level in ("E3", "E4") and not evidence.get("experiment_id"):
            raise errors.PROPOSAL_EVIDENCE_INVALID("升到 E3/E4 需要提供对照实验编号 experiment_id")
        content = dict(item["content"])
        content["evidence_level"] = level
        content["promotion"] = evidence
        if content.get("contract_state") == "trial":
            content["contract_state"] = "promoted"
        version = self._new_version(item_id, content)
        if item["status"] == "monitored":
            self.memory.set_status(item_id, "active")
            # 晋级解除试用 TTL: 清除 expires_at(版本内容保留试用记录)
            self.memory.db.execute(
                "UPDATE memory_items SET expires_at=NULL WHERE id=?", (item_id,))
        self.approvals.create("memory", item_id, f"evidence_{level}", actor, scope=evidence)
        return {"memory_item_id": item_id, "evidence_level": level, "new_version": version}

    # ── 自动生命周期(合同) ──
    def lifecycle_after_outcome(self, item_ids: list[str], passed: bool | None,
                                run_id: str = "") -> list[dict]:
        """一次运行结束后, 对被注入的记忆做自动晋级/回滚/退役判定。
        passed=None(unverified)不触发任何处置——没有证据就不奖惩。"""
        actions: list[dict] = []
        if passed is None:
            return actions  # 未验证: 强度不增强, 不存演示/教训, 不奖惩
        for item_id in item_ids:
            self._record_skill_outcome(item_id, passed, run_id, actions)
            item = self.memory.get(item_id)
            if not item or item["status"] not in INJECTABLE:
                continue
            verified = item.get("verified_outcomes", 0) or 0
            regressions = item.get("regression_count", 0) or 0
            support = max(len(item.get("support_runs", [])), verified)
            # 信用分配(对标 Reflexion 反馈回路): 效用分决定低效用退役/高效用加速
            from ..memory.advanced import credit_decision
            credit = credit_decision(item)
            if credit["action"] == "retire_low_utility" and item["status"] == "active":
                self.retire_memory(
                    item_id,
                    f"效用分 {credit['utility']} 过低(注入 {item.get('usage_count', 0)} 次, "
                    f"回归 {regressions} 次), 合同自动退役",
                    actor="contract", reason_code=contract_mod.LOW_UTILITY)
                actions.append({"memory_item_id": item_id, "action": "deprecated",
                                "reason_code": contract_mod.LOW_UTILITY,
                                "utility": credit["utility"], "run_id": run_id})
                continue
            if (regressions >= self.rollback_regressions and regressions > verified) \
                    or regressions >= self.rollback_regressions + 1:
                self.rollback_memory(
                    item_id,
                    f"注入后回归 {regressions} 次(已验证成功 {verified} 次), 合同自动回滚",
                    actor="contract", reason_code=contract_mod.REGRESSION_ROLLBACK)
                actions.append({"memory_item_id": item_id, "action": "rolled_back",
                                "reason_code": contract_mod.REGRESSION_ROLLBACK,
                                "run_id": run_id})
                continue
            threshold = int((item.get("content") or {}).get(
                "promote_verified") or self.promote_verified)
            accelerated = credit["action"] == "accelerate_promotion" \
                and support >= threshold
            # Beta 后验门(研究建议 2): 晋升需后验下界过阈, 有回归时
            # 3 成功 1 回归下界不足 → 继续试用不误晋升; 无回归行为不变。
            from ..memory.structured import posterior_decision
            posterior = posterior_decision(item, min_samples=threshold)
            if item["status"] == "monitored" \
                    and posterior["action"] == "retire":
                self.retire_memory(
                    item_id,
                    f"后验均值 {posterior['mean']} 过低"
                    f"(helpful {posterior['helpful']}/harmful "
                    f"{posterior['harmful']}), 合同自动退役",
                    actor="contract", reason_code=contract_mod.LOW_UTILITY)
                actions.append({"memory_item_id": item_id,
                                "action": "deprecated",
                                "reason_code": "POSTERIOR_RETIRE",
                                "posterior": posterior, "run_id": run_id})
                continue
            clauses = (item.get("content") or {}).get("contract_clauses") or {}
            if item["status"] == "monitored" and support >= threshold \
                    and not clauses.get("needs_acceptance") \
                    and regressions < verified \
                    and (regressions == 0
                         or posterior["action"] == "promote"):
                from ..memory.typing import canonical_type
                is_lesson = canonical_type(item=item) == "error_lesson"
                code = (contract_mod.ERROR_LESSON_PROMOTED if is_lesson
                        else contract_mod.TRIAL_PROMOTED)
                self.promote_evidence(
                    item_id, "E2",
                    {"contract": code, "run_id": run_id,
                     "verified_outcomes": verified,
                     "support_runs": len(item.get("support_runs", []))},
                    actor="contract")
                if is_lesson:
                    # 转正: 清除弱注入, 避坑规则成为普通记忆
                    self._new_version(item_id, {"weak_injection": False,
                                                "lesson_promoted": True})
                actions.append({"memory_item_id": item_id, "action": "promoted",
                                "reason_code": code,
                                "run_id": run_id})
                continue
            item_cap = int((item.get("content") or {}).get(
                "trial_max_injections") or self.trial_max_injections)
            if item["status"] == "monitored" \
                    and max(verified + regressions,
                            int(item.get("usage_count") or 0)) >= item_cap:
                self.retire_memory(
                    item_id,
                    f"试用注入已达上限 {item_cap} 次仍未达到晋级门槛, 自动退役",
                    actor="contract", reason_code=contract_mod.TRIAL_EXHAUSTED)
                actions.append({"memory_item_id": item_id, "action": "deprecated",
                                "reason_code": contract_mod.TRIAL_EXHAUSTED,
                                "run_id": run_id})
        return actions

    def _record_skill_outcome(self, item_id: str, passed: bool,
                              run_id: str, actions: list[dict]) -> None:
        """技能进化(B): 确定性结果 → 强度更新 + 演示/教训分层记录。

        只对技能类记忆; 失败时定位弱技能并提示修复候选可用,
        但修复版不自动发布(须留出验证 + 合同准入)。"""
        item = self.memory.get(item_id)
        if not item:
            return
        from ..learning.skill_evolution import (
            demonstration_record, is_skill, lesson_record, skill_meta,
            weak_reasons)
        if not is_skill(item):
            return
        self.memory.update_strength(item_id, passed, source="acceptance")
        meta = skill_meta(item)
        if passed:
            self.memory.add_skill_record(item_id, demonstration_record(
                goal=item.get("title", ""), steps=meta["steps"],
                run_id=run_id, layer=meta["layer"]), run_id=run_id)
        else:
            self.memory.add_skill_record(item_id, lesson_record(
                detail="技能注入后确定性验收未通过, 需定位弱点",
                run_id=run_id, layer=meta["layer"],
                tools=[str(st.get("tool")) for st in meta["steps"]
                       if isinstance(st, dict)]), run_id=run_id)
            reasons = weak_reasons(self.memory.get(item_id) or item)
            if reasons:
                actions.append({"memory_item_id": item_id,
                                "action": "skill_weak_detected",
                                "weak_reasons": reasons,
                                "repair_candidate_available": True,
                                "held_out_required": True,
                                "run_id": run_id})

    def merge_duplicate_actives(self) -> list[dict]:
        """双 active 重复记忆合并(2026-12-29 r26 实测: 两条同惯例都晋升
        active/E2, 合同拒弱者取代强者, 重复注入浪费名额)。

        安全门槛: 同命名空间、同类型、双向 detect_relation 都判
        supports/supersedes(同极性近重复)才合并; 对立极性判 conflicts
        永不合并。保留证据更强者(状态>证据等级>已验证>支持>注入),
        计数取 max、support 并集、双向链接(supersedes/superseded_by)
        与双边审计保留, 被并者 status=superseded 停注入不删除。"""
        from ..memory.advanced import detect_relation, has_negation
        from ..memory.temporal import is_currently_valid
        rank = {"E0": 0, "E1": 1, "E2": 2, "E3": 3, "E4": 4}
        def strength(m):
            return (1 if m.get("status") == "active" else 0,
                    rank.get((m.get("content") or {}).get(
                        "evidence_level", "E1"), 1),
                    int(m.get("verified_outcomes") or 0),
                    len(m.get("support_runs") or []),
                    int(m.get("usage_count") or 0))
        def as_candidate(m):
            return {"title": m.get("title", ""),
                    "content": (m.get("content") or {}).get("content", ""),
                    "type": m.get("item_type")}
        actions: list[dict] = []
        items = [m for m in self.memory.list_items()
                 if m.get("status") in INJECTABLE and is_currently_valid(m)]
        merged_away: set[str] = set()
        for i, a in enumerate(items):
            if a["id"] in merged_away:
                continue
            for b in items[i + 1:]:
                if b["id"] in merged_away or a["id"] in merged_away:
                    continue
                if a.get("item_type") != b.get("item_type"):
                    continue
                ns = lambda m: str((m.get("scope") or {}).get(
                    "namespace") or "default")
                if ns(a) != ns(b):
                    continue
                rel_ab = detect_relation(as_candidate(a), b)["relation"]
                rel_ba = detect_relation(as_candidate(b), a)["relation"]
                if rel_ab not in ("supports", "supersedes") or \
                        rel_ba not in ("supports", "supersedes"):
                    continue
                text_of = lambda m: (f"{m.get('title', '')} "
                                     f"{(m.get('content') or {}).get('content', '')}")
                if has_negation(text_of(a)) != has_negation(text_of(b)):
                    continue  # 极性相反永不合并(防线, 不只靠 relation)
                keeper, loser = (a, b) if strength(a) >= strength(b) else (b, a)
                credit = self.memory.merge_duplicate_credit(
                    keeper["id"], loser["id"])
                fresh = self.memory.get(keeper["id"]) or keeper
                merged_from = list((fresh.get("content") or {}).get(
                    "merged_from") or [])
                if loser["id"] not in merged_from:
                    merged_from.append(loser["id"])
                self._new_version(keeper["id"], {"merged_from": merged_from})
                marked = self.memory.mark_superseded(loser["id"], keeper["id"])
                for target, action in ((loser["id"], "merged_into"),
                                       (keeper["id"], "merged_from")):
                    self.approvals.create(
                        "memory", target, action, "contract",
                        scope={"reason": "双 active 同惯例重复合并, 计数取 max",
                               "keeper_id": keeper["id"],
                               "loser_id": loser["id"],
                               "credit": credit,
                               "valid_until": marked.get("valid_until"),
                               "reason_codes": [contract_mod.DUPLICATE_MERGED]})
                merged_away.add(loser["id"])
                actions.append({"memory_item_id": loser["id"],
                                "action": "merged_into",
                                "keeper_id": keeper["id"],
                                "reason_code": contract_mod.DUPLICATE_MERGED,
                                "credit": credit})
        return actions

    def sweep_trial(self) -> list[dict]:
        """清理过期/耗尽的试用记忆(检索前调用), 全部留审计。"""
        actions: list[dict] = []
        now = datetime.datetime.now(datetime.timezone.utc)
        for item in self.memory.list_items(status="monitored"):
            expired = False
            if item.get("expires_at"):
                try:
                    exp = datetime.datetime.fromisoformat(
                        str(item["expires_at"]).replace("Z", "+00:00"))
                    if exp.tzinfo is None:
                        exp = exp.replace(tzinfo=datetime.timezone.utc)
                    expired = exp < now
                except ValueError:
                    expired = True
            cap = int((item.get("content") or {}).get("trial_max_injections")
                      or self.trial_max_injections)
            # 试用耗尽只数有验收结论的注入: 模型限流/空回答的注入
            # (passed=None 不奖惩)不该烧试用预算(2026-12-29 晚晋升
            # 真测: 3 次限流注入把已验证 2 次的记忆推到上限退役)。
            judged = (item.get("verified_outcomes", 0) or 0) + \
                (item.get("regression_count", 0) or 0)
            exhausted = judged >= cap
            # 到上限但已达晋升门槛: 先晋升不退役(sweep 在检索前跑,
            # 旧逻辑无条件退役, 晋升判定永远等不到下一次成功运行)。
            support = max(len(item.get("support_runs", [])),
                          item.get("verified_outcomes", 0) or 0)
            threshold = int((item.get("content") or {}).get(
                "promote_verified") or self.promote_verified)
            if not expired and support >= threshold and \
                    (item.get("regression_count", 0) or 0) < \
                    (item.get("verified_outcomes", 0) or 0):
                self.promote_evidence(
                    item["id"], "E2",
                    {"contract": contract_mod.TRIAL_PROMOTED,
                     "verified_outcomes": item.get("verified_outcomes", 0),
                     "support_runs": len(item.get("support_runs", []))},
                    actor="contract")
                actions.append({"memory_item_id": item["id"],
                                "action": "promoted",
                                "reason_code": contract_mod.TRIAL_PROMOTED})
                continue
            if expired or exhausted:
                code = contract_mod.TRIAL_EXPIRED if expired else contract_mod.TRIAL_EXHAUSTED
                self.retire_memory(item["id"],
                                   "试用期到期, 自动退役" if expired else "试用注入次数耗尽, 自动退役",
                                   actor="contract", reason_code=code)
                actions.append({"memory_item_id": item["id"], "action": "deprecated",
                                "reason_code": code})
        return actions

    def apply_benchmark_disposition(self, item_ids: list[str], report: dict,
                                    experiment_id: str = "") -> list[dict]:
        """benchmark 判定退化 → 参与记忆自动处置; 初步有效 → 试用记忆自动晋级 E3。
        其它判定(天花板/不确定/探索性/无法评估)不奖惩——证据不足。"""
        verdict = str(report.get("verdict", ""))
        actions: list[dict] = []
        if verdict.startswith(("退化", "初步有效")):
            from ..learning.skill_evolution import is_skill
            for _iid in sorted(set(item_ids)):
                _item = self.memory.get(_iid)
                if _item and is_skill(_item):
                    self.memory.update_strength(
                        _iid, verdict.startswith("初步有效"),
                        source="benchmark")
        for item_id in sorted(set(item_ids)):
            item = self.memory.get(item_id)
            if not item or item["status"] not in INJECTABLE:
                continue
            if verdict.startswith("退化"):
                if item["status"] == "monitored":
                    self.rollback_memory(item_id, f"benchmark 判定退化: {verdict}",
                                         actor="contract",
                                         reason_code=contract_mod.BENCHMARK_REGRESSION)
                    action = "rolled_back"
                else:
                    level = (item.get("content") or {}).get("evidence_level", "E1")
                    if level in ("E3", "E4"):
                        # 强证据记忆不因一次实验直接销毁: 降为试用并缩短观察期
                        self.memory.set_status(item_id, "monitored")
                        self.approvals.create(
                            "memory", item_id, "demoted_to_trial", "contract",
                            scope={"reason": verdict,
                                   "reason_code": contract_mod.BENCHMARK_REGRESSION,
                                   "experiment_id": experiment_id})
                        action = "demoted_to_trial"
                    else:
                        self.retire_memory(item_id, f"benchmark 判定退化: {verdict}",
                                           actor="contract",
                                           reason_code=contract_mod.BENCHMARK_REGRESSION)
                        action = "deprecated"
                actions.append({"memory_item_id": item_id, "action": action,
                                "reason_code": contract_mod.BENCHMARK_REGRESSION})
            elif verdict.startswith("初步有效") and (
                    item["status"] == "monitored"
                    or (item.get("content") or {}).get(
                        "evidence_level", "E1") in ("E1", "E2")):
                # active/E2 此前无自动升 E3 路径(只晋升 monitored),
                # 对照实验初步有效同样应给已晋升记忆升证据等级。
                self.promote_evidence(
                    item_id, "E3",
                    {"experiment_id": experiment_id or "benchmark",
                     "contract": contract_mod.BENCHMARK_PROMOTED, "verdict": verdict},
                    actor="contract")
                actions.append({"memory_item_id": item_id, "action": "promoted",
                                "reason_code": contract_mod.BENCHMARK_PROMOTED})
        return actions

    # ── 内部 ──
    def _activate(self, prop: dict, approval_id: str, actor: str,
                  decision: dict | None = None, trial: bool = False) -> str:
        payload = prop["payload"]
        item_id = "mem_" + prop["id"][5:]
        version = self.memory.current_version(item_id) + 1
        scope = (decision or {}).get("scope") or payload.get("scope") or {}
        expires_at = payload.get("expires_at")
        from ..memory.typing import canonical_type, policy_for
        memory_type = (decision or {}).get("memory_type") \
            or payload.get("memory_type") or canonical_type(prop["proposal_type"])
        valid_from = (decision or {}).get("valid_from") \
            or payload.get("valid_from")
        valid_until = (decision or {}).get("valid_until") \
            or payload.get("valid_until")
        content = {"content": payload.get("content", ""),
                   "evidence_level": payload.get("evidence_level", "E1"),
                   "approved_by_approval_id": approval_id,
                   "memory_type": memory_type,
                   "skill": payload.get("skill"),
                   "valid_from": valid_from, "valid_until": valid_until,
                   "skill_version": payload.get("skill_version"),
                   "skill_parent_id": payload.get("skill_parent_id", ""),
                   "layer": payload.get("layer")}
        if actor != "user":
            content["source"] = actor
        if payload.get("contract_clauses"):
            # 教一次即合同的验收/退出条款必须落库(2026-12-31 学错实测发现
            # 条款此前只在候选里, 发布后丢失, 信用分配无从核对是否照做)
            content["contract_clauses"] = payload["contract_clauses"]
        if trial:
            # M3: 试用参数按类型覆盖(错误教训更长观察期/更多注入机会)
            tpol = (decision or {}).get("type_policy") or {}
            pol = policy_for(memory_type)
            cap = tpol.get("trial_max_injections") or pol["trial_max_injections"] \
                or self.trial_max_injections
            ttl = tpol.get("trial_ttl_days") or pol["trial_ttl_days"] \
                or self.trial_ttl_days
            expires_at = (datetime.datetime.now(datetime.timezone.utc)
                          + datetime.timedelta(days=int(ttl))).isoformat()
            content.update({
                "contract_state": "trial",
                "trial_max_injections": int(cap),
                "trial_ttl_days": int(ttl),
                "promote_verified": tpol.get("promote_verified")
                or pol["promote_verified"] or self.promote_verified,
                "weak_injection": bool((decision or {}).get(
                    "weak_injection", pol["weak_injection"])),
                "contract_reason_codes": (decision or {}).get("reason_codes", []),
            })
        strength = None
        if payload.get("skill"):
            from ..learning.skill_evolution import initial_strength
            # 合同试用发布来自确定性验收通过的运行: 初始强度记一次通过;
            # 人工 approve 不冒充验证通过。
            strength = initial_strength(verified=(actor == "contract"))
            content["strength"] = strength
        self.memory.upsert_item(
            item_id, prop["proposal_type"], "monitored" if trial else "active",
            str(payload.get("title", ""))[:200], scope, version, content,
            list(prop.get("source_refs", [])), expires_at=expires_at,
            valid_from=valid_from, valid_until=valid_until,
            strength=strength if strength is not None
            else self.memory._KEEP)
        if payload.get("skill"):
            for rec in (payload.get("demonstrations") or []):
                self.memory.add_skill_record(
                    item_id, {**rec, "kind": "demonstration"})
            for rec in (payload.get("lessons") or []):
                self.memory.add_skill_record(
                    item_id, {**rec, "kind": "lesson"})
        return item_id

    def _new_version(self, item_id: str, overlay: dict) -> int:
        item = self.memory.get(item_id)
        if not item:
            return 0
        content = {**item["content"], **overlay}
        version = self.memory.current_version(item_id) + 1
        self.memory.upsert_item(item_id, item["item_type"], item["status"], item["title"],
                                item["scope"], version, content, item.get("evidence", []),
                                expires_at=item.get("expires_at"))
        return version

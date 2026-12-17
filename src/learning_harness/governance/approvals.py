# -*- coding: utf-8 -*-
"""approvals — 学习发布门(§9.2 / GOV-001~009)。

三件事严格分开: 证据验证(validated) ≠ 用户批准(approved) ≠ 执行权限。
这里的每个操作都写审计记录; 重复批准是幂等的; 每次修改都产生新版本, 旧版本保留。
"""
from __future__ import annotations

from ..core import errors
from ..core.enums import ProposalStatus

APPROVABLE = {ProposalStatus.VALIDATED.value, ProposalStatus.PENDING_REVIEW.value}


class GovernanceService:
    def __init__(self, proposals, memory, approvals):
        self.proposals = proposals
        self.memory = memory
        self.approvals = approvals

    # ── 批准 / 拒绝 ──
    def approve(self, pid: str, actor: str = "user", note: str = "") -> dict:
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
        aid = self.approvals.create("proposal", pid, "approved", actor, scope={"note": note})
        item_id = self._activate(prop, aid, actor)
        self.proposals.set_status(pid, ProposalStatus.APPROVED.value,
                                  {**prop["validation"], "approval_id": aid,
                                   "memory_item_id": item_id, "actor": actor,
                                   **({"source": "auto", "note": note} if actor == "auto" else {})})
        return {"proposal_id": pid, "idempotent": False, "approval_id": aid,
                "memory_item_id": item_id}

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
        """GOV-007: 撤销一次批准 → 对应知识立刻停止注入, 并保留历史版本。"""
        prop = self.proposals.get(pid)
        if not prop or prop["status"] != ProposalStatus.APPROVED.value:
            raise errors.PROPOSAL_EVIDENCE_INVALID("只有已批准的提案可以撤销")
        item_id = prop["validation"].get("memory_item_id", "")
        self.approvals.create("proposal", pid, "revoked", actor, scope={"reason": reason})
        if item_id and self.memory.get(item_id):
            self._new_version(item_id, {"revoked": True, "reason": reason,
                                        "revoked_by_approval_of": pid})
            self.memory.set_status(item_id, "rolled_back")
        self.proposals.set_status(pid, ProposalStatus.ROLLED_BACK.value,
                                  {**prop["validation"], "revoked_reason": reason})
        return {"proposal_id": pid, "revoked": True, "memory_item_id": item_id}

    # ── 知识生命周期 ──
    def rollback_memory(self, item_id: str, reason: str) -> dict:
        """GOV-005: 回滚 = 生成新版本并把状态置为 rolled_back, 旧版本全部保留。"""
        item = self.memory.get(item_id)
        if not item:
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"记忆不存在: {item_id}")
        if item["status"] not in ("active", "monitored"):
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"状态为 {item['status']} 的记忆不可回滚")
        version = self._new_version(item_id, {"rolled_back": True, "reason": reason,
                                              "rolled_back_from_version": self.memory.current_version(item_id)})
        self.memory.set_status(item_id, "rolled_back")
        self.approvals.create("memory", item_id, "rolled_back", "user", scope={"reason": reason})
        return {"memory_item_id": item_id, "rolled_back": True, "new_version": version}

    def retire_memory(self, item_id: str, reason: str = "") -> dict:
        """退役: 停止注入但保留内容(可人工恢复)。"""
        item = self.memory.get(item_id)
        if not item or item["status"] != "active":
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"状态不符, 无法退役: {item_id}")
        self.memory.set_status(item_id, "deprecated")
        self.approvals.create("memory", item_id, "deprecated", "user", scope={"reason": reason})
        return {"memory_item_id": item_id, "status": "deprecated"}

    def promote_evidence(self, item_id: str, level: str, evidence: dict) -> dict:
        """证据等级只能升不能凭空来: E2 需 ≥3 个独立运行支持; E3/E4 需要对照实验编号。"""
        if level not in ("E2", "E3", "E4"):
            raise errors.PROPOSAL_EVIDENCE_INVALID("只能提升到 E2 / E3 / E4")
        item = self.memory.get(item_id)
        if not item or item["status"] != "active":
            raise errors.PROPOSAL_EVIDENCE_INVALID(f"记忆不存在或非 active: {item_id}")
        if level == "E2" and len(item.get("support_runs", [])) < 3:
            raise errors.PROPOSAL_EVIDENCE_INVALID("升到 E2 需要至少 3 个独立运行的支持")
        if level in ("E3", "E4") and not evidence.get("experiment_id"):
            raise errors.PROPOSAL_EVIDENCE_INVALID("升到 E3/E4 需要提供对照实验编号 experiment_id")
        content = dict(item["content"])
        content["evidence_level"] = level
        content["promotion"] = evidence
        version = self._new_version(item_id, content)
        self.approvals.create("memory", item_id, f"evidence_{level}", "user", scope=evidence)
        return {"memory_item_id": item_id, "evidence_level": level, "new_version": version}

    # ── 内部 ──
    def _activate(self, prop: dict, approval_id: str, actor: str) -> str:
        payload = prop["payload"]
        item_id = "mem_" + prop["id"][5:]
        version = self.memory.current_version(item_id) + 1
        self.memory.upsert_item(
            item_id, prop["proposal_type"], "active", str(payload.get("title", ""))[:200],
            payload.get("scope") or {}, version,
            {"content": payload.get("content", ""),
             "evidence_level": payload.get("evidence_level", "E1"),
             "approved_by_approval_id": approval_id,
             **({"source": "auto"} if actor == "auto" else {}),
             "skill": payload.get("skill")},
            list(prop.get("source_refs", [])), expires_at=payload.get("expires_at"))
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

# -*- coding: utf-8 -*-
"""proposals — 候选提案的 证据校验 / 新颖性 / 冲突 检测与登记(LRN-003~007)。

有效提案默认待审；auto 模式由治理服务发布并保留审批记录。
"""
from __future__ import annotations

import re

from ..core import errors
from .skills import SkillCandidate

ALLOWED_TYPES = {"rule", "failure_pattern", "constraint", "fact", "preference", "skill"}


def valid_ref_set(trajectory_text: str) -> set[str]:
    """从轨迹文本里抽出所有可引用编号: [step_12] / [run] / [result] / [call a1b2]。
    call 以轨迹里的原样 "call a1b2" 为准(模型就是照着轨迹引用的), 裸编号也接受。"""
    refs = set(re.findall(r"^\[(step_\d+|run|result)\]", trajectory_text, re.M))
    for call_id in re.findall(r"^\[call ([A-Za-z0-9_\-]+)\]", trajectory_text, re.M):
        refs.update((f"call {call_id}", call_id))
    return refs


def check_evidence(payload: dict, valid_refs: set[str]) -> dict:
    """LRN-003/004: observed 必须带证据; 引用的证据必须真实存在; 不能混淆 observed 与 hypothesis。"""
    problems = []
    for obs in payload.get("observations", []):
        refs = [str(r) for r in obs.get("evidence_refs", [])]
        missing = [r for r in refs + [str(r) for r in obs.get("dropped_refs", [])]
                   if r not in valid_refs]   # Reflector 已剔除的引用也要点名, 不能只报"缺证据"
        if missing:
            problems.append(f"evidence_ref 不存在于轨迹: {', '.join(missing[:3])}")
        if obs.get("claim_type") == "observed" and not refs and not missing:
            problems.append(f"observed 缺 evidence_refs: {str(obs.get('claim', ''))[:50]}")
    return {"valid": not problems, "problems": problems}


def check_proposal_evidence(prop: dict, valid_refs: set[str]) -> dict:
    problems = []
    refs = [str(r) for r in prop.get("evidence_refs", [])]
    missing = [r for r in refs + [str(r) for r in prop.get("dropped_refs", [])]
               if r not in valid_refs]
    if missing:
        problems.append(f"evidence_ref 不存在于轨迹: {', '.join(missing[:3])}")
    if not refs and not missing:
        problems.append("提案没有 evidence_refs —— 没有证据的候选不予登记")
    if not str(prop.get("content", "")).strip():
        problems.append("提案 content 为空")
    if not (prop.get("scope") or {}):
        problems.append("提案没有 scope —— 无适用范围的知识不予登记")
    return {"valid": not problems, "problems": problems}


def check_novelty(prop: dict, existing: list[dict]) -> dict:
    """LRN-006: 与已有规则标题高度重复 → 不新建, 记为对已有规则的一次支持。"""
    title = _norm(prop.get("title", ""))
    for item in existing:
        other = _norm(item.get("title", ""))
        if not other:
            continue
        if title == other or (len(title) >= 8 and (title in other or other in title)):
            return {"novel": False, "duplicate_of": item["id"]}
    return {"novel": True, "duplicate_of": None}


def check_conflict(prop: dict, existing_active: list[dict]) -> list[str]:
    """LRN-007: 同 scope 且主题词重叠但类型相反(如 rule 与 constraint) → 标记冲突, 供审批时人工判断。"""
    conflicts = []
    mine = _words(prop.get("title", ""))
    for item in existing_active:
        if item.get("item_type") == prop.get("type"):
            continue
        if len(mine & _words(item.get("title", ""))) >= 2:
            conflicts.append(item["id"])
    return conflicts


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def _words(s: str) -> set[str]:
    """主题词: 英文取 ≥4 字母的词, 中文取相邻两字(与检索分词一致)。
    只认英文词的话, 中文记忆之间永远检测不到冲突。"""
    from ..memory.retriever import tokens   # 延迟导入: retriever 不依赖本模块, 无环
    return {t for t in tokens(s) if len(t) >= 4 or re.search(r"[\u4e00-\u9fff]", t)}


class ProposalService:
    def __init__(self, proposals: ProposalRepo, memory, valid_refs: set[str] | None = None,
                 registered_tools: list[str] | None = None, autonomy: str = "review", governance=None):
        self.autonomy = autonomy
        self.governance = governance
        self.proposals = proposals
        self.memory = memory
        self.valid_refs = valid_refs or set()
        self.registered_tools = set(registered_tools or [])

    def submit(self, reflection: dict, run_id: str) -> list[dict]:
        """登记反思产出的每一条候选。返回每条的处置摘要。"""
        out = []
        evidence_check = check_evidence(reflection, self.valid_refs)
        existing = self.memory.list_items()
        active = [m for m in existing if m.get("status") == "active"]
        for raw in reflection.get("proposals", []):
            title = str(raw.get("title", ""))[:200]
            if raw.get("type") not in ALLOWED_TYPES:
                out.append({"status": "rejected", "title": title, "reason": f"不支持的提案类型: {raw.get('type')}"})
                continue
            if not evidence_check["valid"]:
                pid = self._store(raw, run_id, "validation_failed",
                                  {"valid": False, "problems": evidence_check["problems"]})
                out.append({"status": "validation_failed", "id": pid, "title": title,
                            "problems": evidence_check["problems"]})
                continue
            ev = check_proposal_evidence(raw, self.valid_refs)
            skill_check = self._check_skill(raw)
            if not ev["valid"] or not skill_check["valid"]:
                pid = self._store(raw, run_id, "validation_failed",
                                  {"valid": False, "problems": ev["problems"] + skill_check["problems"]})
                out.append({"status": "validation_failed", "id": pid, "title": title,
                            "problems": ev["problems"] + skill_check["problems"]})
                continue
            novelty = check_novelty(raw, existing)
            if not novelty["novel"]:
                support = self.memory.add_support(novelty["duplicate_of"], run_id)
                out.append({"status": "merged_support", "title": title,
                            "duplicate_of": novelty["duplicate_of"], "support_runs": support})
                continue
            if self.autonomy == "auto":
                # 同批次中较早发布的记忆也要参与去重和冲突检查。
                active = [m for m in existing if m.get("status") == "active"]
            conflicts = check_conflict(raw, active)
            pid = self._store(raw, run_id, "pending_review",
                              {"valid": True, "problems": [], "conflicts": conflicts,
                               "evidence_check": evidence_check,
                               "note": "单次运行的证据最多到 E1; 冲突项需人工判断" if conflicts else ""})
            if self.autonomy == "auto":
                prop = self.proposals.get(pid)
                if prop["status"] == "validation_failed":
                    out.append({"status": "validation_failed", "id": pid, "title": title,
                                "problems": prop["validation"]["problems"]})
                    continue
                if self.governance is None:
                    from ..governance.approvals import GovernanceService
                    from ..persistence.repositories import ApprovalRepo
                    self.governance = GovernanceService(self.proposals, self.memory,
                                                        ApprovalRepo(self.proposals.db))
                result = self.governance.approve(pid, actor="auto", note="auto-promoted")
                for old_id in conflicts:
                    self.memory.set_status(old_id, "superseded")
                existing = self.memory.list_items()
                out.append({"status": "active", "id": pid, "title": title, "type": raw["type"],
                            "conflicts": conflicts, "memory_item_id": result["memory_item_id"],
                            "note": "auto-promoted", "source": "auto"})
                continue
            out.append({"status": "pending_review", "id": pid, "title": title,
                        "type": raw.get("type"), "conflicts": conflicts})
        return out

    def _check_skill(self, raw: dict) -> dict:
        if raw.get("type") != "skill":
            return {"valid": True, "problems": []}
        steps = raw.get("steps") or []
        if not steps:
            return {"valid": False, "problems": ["技能候选必须包含 steps(声明式步骤), 不接受空技能"]}
        missing = sorted({str(s.get("tool", "")) for s in steps} - self.registered_tools)
        if missing:
            return {"valid": False, "problems": [f"技能引用了未注册的工具: {', '.join(missing)}"]}
        return {"valid": True, "problems": []}

    def _store(self, raw: dict, run_id: str, status: str, validation: dict) -> str:
        payload = {k: v for k, v in raw.items() if k not in ("steps",)}
        if raw.get("type") == "skill":
            try:
                cand = SkillCandidate(
                    name=str(raw.get("title", "skill")), description=str(raw.get("content", "")),
                    steps=raw.get("steps") or [], input_schema={}, output_schema={},
                    required_tools=sorted({str(s.get("tool", "")) for s in raw.get("steps") or []}),
                    preconditions=list((raw.get("scope") or {}).get("preconditions", [])),
                    failure_conditions=list(raw.get("counterexamples", [])))
                payload["skill"] = cand.to_dict()
            except (TypeError, ValueError) as e:
                status, validation = "validation_failed", {"valid": False, "problems": [f"技能结构非法: {e}"]}
        # 单次运行的反思最多给出 E1; E3/E4 只能来自对照实验(governance.promote_evidence)
        level = str(raw.get("evidence_level", "E1"))
        if level not in ("E0", "E1", "E2"):
            payload["requested_evidence_level"] = level
        payload["evidence_level"] = "E1"
        pid = self.proposals.create(str(raw.get("type", "rule")), payload, list(raw.get("evidence_refs", [])),
                                    run_id=run_id, status=status)
        self.proposals.set_status(pid, status, validation)
        return pid


__all__ = ["ProposalService", "check_evidence", "check_proposal_evidence", "check_novelty",
           "check_conflict", "valid_ref_set", "errors"]

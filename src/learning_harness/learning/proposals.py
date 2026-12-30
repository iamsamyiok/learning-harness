# -*- coding: utf-8 -*-
"""proposals — 候选提案的 证据校验 / 新颖性 / 冲突 检测与登记(LRN-003~007)。

默认走自动学习合同(v0.6): 通过证据校验的候选由合同判定自动发布为试用记忆
或自动拒绝, 不等待人工审批; learning_mode="review" 时才进入旧版待审队列。
"""
from __future__ import annotations

import copy
import re

from ..core import errors
from .skills import SkillCandidate

ALLOWED_TYPES = {"rule", "failure_pattern", "constraint", "fact", "preference",
                 "skill", "convention", "procedure", "error_lesson"}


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
    """LRN-007: 标题同主题(相似度 ≥0.4)且类型相反(如 rule 与 constraint)
    → 标记冲突, 交合同判定。只数重叠词会误判: 不同惯例的标题普遍共享
    write/file 等模板词, 曾导致无关记忆被当冲突取代(2026-12-18 实测)。"""
    from ..memory.advanced import text_similarity
    conflicts = []
    for item in existing_active:
        if item.get("item_type") == prop.get("type"):
            continue
        if text_similarity(str(prop.get("title", "")), str(item.get("title", ""))) >= 0.4:
            conflicts.append(item["id"])
    return conflicts


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def _words(s: str) -> set[str]:
    """主题词: 英文取 ≥4 字母的词, 中文取相邻两字(与检索分词一致)。
    只认英文词的话, 中文记忆之间永远检测不到冲突。"""
    from ..memory.retriever import tokens   # 延迟导入: retriever 不依赖本模块, 无环
    return {t for t in tokens(s) if len(t) >= 4 or re.search(r"[\u4e00-\u9fff]", t)}


# 0.15.2 反思质量门槛: 只有否定、没有具体做法的候选("不要只写文件")
# 对下一次任务毫无指导, 还会在界面展示成"学到一条不靠谱已丢掉"。
# 这类候选直接判 validation_failed 存档(学习情况页可查), 不进合同、
# 不在聊天里展示。带具体替代做法的否定("不要只写文件, 要给预览链接
# 让用户点开")是可执行的, 放行。
_VAGUE_NEGATION = ("不要只", "不能只", "别只", "不要仅", "不能仅", "不要光", "不能光")
_VAGUE_PLATITUDE = ("认真一点", "仔细一点", "注意质量", "做好一点", "更加努力",
                    "be more careful", "try harder", "do better")
_ACTIONABLE_MARKERS = ("改用", "改为", "应该", "应当", "需要", "必须", "先", "再",
                       "使用", "用 ", "调用", "运行", "检查", "验证", "给", "提供",
                       "点击", "预览", "链接", "workspace.", "shell.", "http",
                       "use ", "run ", "check ", "verify ", "instead", "rather")


def vague_problems(prop: dict) -> list[str]:
    """无具体可执行内容的候选 → 问题列表(空 = 通过质量门槛)。"""
    text = f"{prop.get('title', '')} {prop.get('content', '')}".strip()
    low = text.lower()
    if any(w in low for w in _VAGUE_PLATITUDE):
        return ["候选只有空泛要求, 没有具体可执行的做法"]
    if any(w in text for w in _VAGUE_NEGATION):
        # 否定之后必须跟具体替代做法才可执行
        tail = text
        for w in _VAGUE_NEGATION:
            if w in tail:
                tail = tail.split(w, 1)[1]
                break
        # "不要只写文件" 的尾巴只有被否定的动作本身; 出现转折/替代标记才算有做法
        for w in _VAGUE_NEGATION:  # 标题+内容重复时尾巴里还有"不要", 先剔掉
            tail = tail.replace(w, "")
        if not any(m in tail for m in ("还要", "而要", "应该", "应当", "改用", "改为",
                                       "给", "提供", "点击", "预览", "链接", "运行",
                                       "检查", "验证", "instead", "rather")):
            return ["候选只有否定(不要只…), 没说具体该怎么做"]
    return []


class ProposalService:
    def __init__(self, proposals, memory, valid_refs: set[str] | None = None,
                 registered_tools: list[str] | None = None, autonomy: str | None = None,
                 governance=None, learning_mode: str | None = None,
                 contract_cfg: dict | None = None):
        # autonomy 是旧参数: "auto" 等价于合同模式, "review" 等价于人工待审。
        # 两者都未给时默认合同模式(v0.6 起学习发布不再等待人工审批)。
        if learning_mode is None:
            learning_mode = "review" if autonomy == "review" else "contract"
        self.learning_mode = learning_mode
        self.autonomy = autonomy or ("auto" if learning_mode == "contract" else "review")
        self.contract_cfg = contract_cfg or {}
        self.governance = governance
        self.proposals = proposals
        self.memory = memory
        self.valid_refs = valid_refs or set()
        self.registered_tools = set(registered_tools or [])

    def _gov(self):
        if self.governance is None:
            from ..governance.approvals import GovernanceService
            from ..persistence.repositories import ApprovalRepo
            self.governance = GovernanceService(self.proposals, self.memory,
                                                ApprovalRepo(self.proposals.db),
                                                contract_cfg=self.contract_cfg)
        return self.governance

    def submit(self, reflection: dict, run_id: str, context: dict | None = None) -> list[dict]:
        """登记反思产出的每一条候选。返回每条的处置摘要(含合同决定与原因码)。

        context: {passed, outcome, task_type, goal} —— 来源运行的确定性
        验收结论是合同准入的必要条件; 缺省视为 unverified(fail-closed)。
        goal(可选)用于把来源任务的主题词补进 scope.keywords(M2)。"""
        from ..governance import contract as contract_mod
        out = []
        evidence_check = check_evidence(reflection, self.valid_refs)
        namespace = str((context or {}).get("namespace") or "default")
        existing = [m for m in self.memory.list_items()
                    if str((m.get("scope") or {}).get("namespace") or "default") == namespace]
        for raw in reflection.get("proposals", []):
            # 深拷贝: 下方会往 scope 写 namespace/keywords, 不能污染调用方
            # 的 dict(共享候选 dict 跨命名空间复用时曾被写死旧 namespace,
            # 随机顺序下巩固合并失效)
            raw = copy.deepcopy(raw)
            # 脱敏惯例的示例常含完整手机号(「13812345678 写成
            # 138****5678」), 合同 PII 扫描会整条误拒、惯例学不到
            # (2026-12-30 手机号族真测)。仅当候选明说打星/脱敏/掩码
            # 时把示例号码先处理再进合同; 无脱敏语境的号码仍按
            # PII 拒绝, 不放松写入侧防护。源号码中间四位换 XXXX
            # 占位而非 ****: 直接打星会让示例变成「138****5678 写成
            # 138****5678」同义反复, 模型学不到变换(2026-12-30
            # 第七族配对批1 有记忆仅 1/5 真测定位)。
            _cand_text = f"{raw.get('title', '')} {raw.get('content', '')}"
            if any(m in _cand_text for m in
                   ("打星", "脱敏", "掩码", "****", "mask")):
                import re as _re
                for _field in ("title", "content"):
                    if isinstance(raw.get(_field), str):
                        raw[_field] = _re.sub(
                            r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)",
                            r"\1XXXX\2", raw[_field])
            title = str(raw.get("title", ""))[:200]
            if raw.get("type") not in ALLOWED_TYPES:
                out.append({"status": "rejected", "title": title,
                            "reason": f"不支持的提案类型: {raw.get('type')}",
                            "reason_codes": [contract_mod.EVIDENCE_INVALID]})
                continue
            ev = check_proposal_evidence(raw, self.valid_refs)
            skill_check = self._check_skill(raw)
            problems = ([] if evidence_check["valid"] else evidence_check["problems"]) \
                + ev["problems"] + skill_check["problems"] + vague_problems(raw)
            if problems:
                pid = self._store(raw, run_id, "validation_failed",
                                  {"valid": False, "problems": problems,
                                   "contract": {"action": "reject",
                                                "reason_codes": [contract_mod.EVIDENCE_INVALID],
                                                "detail": "; ".join(problems)}})
                out.append({"status": "validation_failed", "id": pid, "title": title,
                            "problems": problems,
                            "reason_codes": [contract_mod.EVIDENCE_INVALID]})
                continue
            # 巩固(对标 A-MEM/Mem0): 近重复合并为支持, 关系 supports/conflicts/
            # supersedes 全部记录; 命名空间外记忆不参与, 防跨域泄漏与误合并。
            from ..memory.advanced import consolidate
            raw.setdefault("scope", {})
            if isinstance(raw["scope"], dict):
                raw["scope"].setdefault("namespace", namespace)
                # M2 来源主题词: 反思器写的标题/内容多为英文, 用户后续目标
                # 多为中文, 主题词跨语言零重叠曾让相关记忆检索不到
                # (2026-12-18 惯例迁移 20/36 失败为检索挤出)。把来源目标
                # 的主题词(去模板词)补进 scope.keywords, 记忆自带来源
                # 任务的主题词汇, 检索时可与同主题目标直接匹配。
                goal_text = str((context or {}).get("goal") or "")
                if goal_text:
                    from ..memory.retriever import ordered_subject_terms
                    # 标题/内容主题词优先: 来源目标常以明教框架开头
                    # (记住我的惯例：…), 目标词排前面会被合同截断到
                    # 只剩框架词, 真主题(备份/错别字)在标题里
                    # (2026-12-29 注入精度真测; 2026-12-30 第十二族)。
                    subjects = ordered_subject_terms(
                        f"{raw.get('title', '')} {raw.get('content', '')}",
                        limit=8)
                    subjects += [s for s in ordered_subject_terms(
                        goal_text, limit=10) if s not in subjects]
                    existing_kw = [str(k) for k in
                                   (raw["scope"].get("keywords") or [])]
                    merged = existing_kw + [t for t in subjects
                                            if t not in existing_kw]
                    if merged:
                        raw["scope"]["keywords"] = merged[:16]
            from ..memory.temporal import is_currently_valid
            current = [m for m in existing
                       if m.get("status") in ("active", "monitored")
                       and is_currently_valid(m)]
            consolidation = consolidate(raw, current)
            novelty = check_novelty(raw, current)
            if novelty["novel"] and consolidation["best"]["relation"] == "supports":
                novelty = {"novel": False,
                           "duplicate_of": consolidation["best"]["target_id"]}
            if not novelty["novel"]:
                support = self.memory.add_support(novelty["duplicate_of"], run_id)
                actions = []
                if self.learning_mode == "contract":
                    actions = self._gov().lifecycle_after_outcome(
                        [novelty["duplicate_of"]], (context or {}).get("passed"), run_id)
                out.append({"status": "merged_support", "title": title,
                            "duplicate_of": novelty["duplicate_of"],
                            "support_runs": support, "contract_actions": actions,
                            "relation": "supports",
                            "reason_codes": [contract_mod.CONSOLIDATED_SUPPORT],
                            "consolidation": consolidation})
                existing = [m for m in self.memory.list_items()
                            if str((m.get("scope") or {}).get("namespace") or "default") == namespace]
                continue
            # 同极性近重复撞上已晋升 active/E2: 合同按弱不覆盖强拒绝,
            # 但候选内容并不入记忆, 拒绝纯浪费一次已验证支持。改走
            # merged_support 巩固强记忆(内容不落盘, 无投毒面); 极性
            # 相反是真冲突, 仍交合同拒绝, 不合并。
            best_rel = consolidation["best"]
            if best_rel["relation"] == "supersedes" \
                    and (context or {}).get("passed") is True:
                from ..memory.advanced import has_negation
                target = next((m for m in current
                               if m["id"] == best_rel["target_id"]), None)
                level = (target or {}).get("content", {}).get(
                    "evidence_level", "E1") if target else "E1"
                cand_neg = has_negation(
                    f"{raw.get('title', '')} {raw.get('content', '')}")
                exist_neg = has_negation(
                    f"{target.get('title', '')} "
                    f"{(target.get('content') or {}).get('content', '')}"
                ) if target else not cand_neg
                if target and target.get("status") == "active" \
                        and level in ("E2", "E3", "E4") \
                        and cand_neg == exist_neg:
                    support = self.memory.add_support(target["id"], run_id)
                    actions = []
                    if self.learning_mode == "contract":
                        actions = self._gov().lifecycle_after_outcome(
                            [target["id"]], True, run_id)
                    out.append({"status": "merged_support", "title": title,
                                "duplicate_of": target["id"],
                                "support_runs": support,
                                "contract_actions": actions,
                                "relation": "supersedes",
                                "reason_codes": [contract_mod.DUPLICATE_MERGED],
                                "consolidation": consolidation})
                    existing = [m for m in self.memory.list_items()
                                if str((m.get("scope") or {}).get("namespace")
                                       or "default") == namespace]
                    continue
            injectable = current
            conflict_ids = check_conflict(raw, injectable)
            # 巩固关系只取最强一条进合同处置: 一条新记忆至多取代它真正
            # 更新的那条旧记忆, 不因模板化措辞相似而批量 supersede 无关项。
            best = consolidation["best"]
            if best["relation"] in ("conflicts", "supersedes") \
                    and best["target_id"] not in conflict_ids:
                conflict_ids.append(best["target_id"])
            conflicts = [m for m in injectable if m["id"] in conflict_ids]
            if self.learning_mode == "review":
                pid = self._store(raw, run_id, "pending_review",
                                  {"valid": True, "problems": [], "conflicts": conflict_ids,
                                   "evidence_check": evidence_check,
                                   "note": "单次运行的证据最多到 E1; 冲突项由学习合同判定" if conflict_ids else ""})
                out.append({"status": "pending_review", "id": pid, "title": title,
                            "type": raw.get("type"), "conflicts": conflict_ids})
                continue
            decision = contract_mod.evaluate_candidate(
                raw, context=context, conflicts=conflicts)
            pid = self._store(raw, run_id, "pending_review",
                              {"valid": True, "problems": [], "conflicts": conflict_ids,
                               "relations": consolidation["relations"],
                               "evidence_check": evidence_check, "contract": decision})
            gov = self._gov()
            if decision["action"] == "reject":
                gov.auto_reject(pid, decision)
                out.append({"status": "rejected", "id": pid, "title": title,
                            "type": raw.get("type"), "conflicts": conflict_ids,
                            "reason": decision["detail"],
                            "reason_codes": decision["reason_codes"],
                            "decision": decision})
                continue
            result = gov.approve(pid, actor="contract", note="contract-trial",
                                 decision=decision, trial=True)
            rel_by_id = {r["target_id"]: r["relation"]
                         for r in consolidation["relations"]}
            for old_id in decision.get("supersede", []):
                if rel_by_id.get(old_id) == "supersedes":
                    # 同极性换措辞取代: 继承已验证计数, 晋升不清零;
                    # 冲突取代(明改惯例)不继承, 新惯例从零试用。
                    self.memory.inherit_credit(
                        result["memory_item_id"], old_id)
                marked = self.memory.mark_superseded(
                    old_id, result["memory_item_id"])
                gov.approvals.create(
                    "memory", old_id, "superseded", "contract",
                    scope={"reason": "被新试用记忆取代",
                           "by_proposal": pid,
                           "by_memory_item_id": result["memory_item_id"],
                           "valid_until": marked.get("valid_until"),
                           "reason_codes": decision["reason_codes"]})
            existing = [m for m in self.memory.list_items()
                        if str((m.get("scope") or {}).get("namespace") or "default") == namespace]
            out.append({"status": "monitored", "id": pid, "title": title,
                        "type": raw["type"], "conflicts": conflict_ids,
                        "memory_item_id": result["memory_item_id"],
                        "reason_codes": decision["reason_codes"],
                        "decision": decision, "source": "contract",
                        "superseded": decision.get("supersede", [])})
        return out

    def _check_skill(self, raw: dict) -> dict:
        # procedure 可带 steps(等同 skill 校验); 无 steps 的 procedure 是
        # 文字流程, 允许。skill 仍必须带 steps。
        if raw.get("type") == "procedure" and not raw.get("steps"):
            return {"valid": True, "problems": []}
        if raw.get("type") not in ("skill", "procedure"):
            return {"valid": True, "problems": []}
        steps = raw.get("steps") or []
        if not steps:
            return {"valid": False, "problems": ["技能候选必须包含 steps(声明式步骤), 不接受空技能"]}
        missing = sorted({str(s.get("tool", "")) for s in steps} - self.registered_tools)
        if missing:
            return {"valid": False, "problems": [f"技能引用了未注册的工具: {', '.join(missing)}"]}
        parent_id = str(raw.get("skill_parent_id") or "")
        if parent_id:
            parent = self.memory.get(parent_id)
            if not parent:
                return {"valid": False,
                        "problems": [f"技能父版不存在: {parent_id}"]}
            from .skill_evolution import skill_meta
            want = skill_meta(parent)["version"] + 1
            try:
                got = int(raw.get("skill_version") or 1)
            except (TypeError, ValueError):
                got = 0
            if got != want:
                return {"valid": False,
                        "problems": [f"修复版版本号应为父版+1({want}), 收到 {got}"]}
        return {"valid": True, "problems": []}

    def _store(self, raw: dict, run_id: str, status: str, validation: dict) -> str:
        # 理解层: 候选落盘前附因果结构(规则/原因/边界), 缺层标记不编造
        from .understanding import enrich_candidate
        raw = enrich_candidate(raw)
        from .general import tag_candidate
        raw = tag_candidate(raw)
        payload = {k: v for k, v in raw.items()
                   if k not in ("steps", "held_out_required", "weak_reasons")}
        from .skill_evolution import sanitize_records
        if payload.get("demonstrations"):
            payload["demonstrations"] = sanitize_records(payload["demonstrations"])
        if payload.get("lessons"):
            payload["lessons"] = sanitize_records(payload["lessons"])
        from ..memory.typing import canonical_type
        payload["memory_type"] = canonical_type(raw.get("type"))
        if raw.get("type") in ("skill", "procedure") and raw.get("steps"):
            try:
                cand = SkillCandidate(
                    name=str(raw.get("title", "skill")), description=str(raw.get("content", "")),
                    steps=raw.get("steps") or [], input_schema={}, output_schema={},
                    required_tools=sorted({str(s.get("tool", "")) for s in raw.get("steps") or []}),
                    preconditions=list((raw.get("scope") or {}).get("preconditions", [])),
                    failure_conditions=list(raw.get("counterexamples", [])))
                skill_dict = cand.to_dict()
                from .skill_evolution import classify_layer
                layer = raw.get("layer")
                if layer not in ("general", "task_specific"):
                    layer = classify_layer(
                        raw.get("scope") or {},
                        f"{raw.get('title', '')} {raw.get('content', '')}")
                try:
                    version = max(1, int(raw.get("skill_version") or 1))
                except (TypeError, ValueError):
                    version = 1
                skill_dict.update({
                    "version": version,
                    "parent_id": str(raw.get("skill_parent_id") or ""),
                    "layer": layer,
                    "demonstrations": sanitize_records(
                        raw.get("demonstrations")),
                    "lessons": sanitize_records(raw.get("lessons")),
                })
                payload["skill"] = skill_dict
                payload["skill_version"] = version
                payload["skill_parent_id"] = skill_dict["parent_id"]
                payload["layer"] = layer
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

# -*- coding: utf-8 -*-
"""archive_evolution — 受控自改(吸收批次 E, DGM/ALMA 扩展)。

借 Darwin Gödel Machine(档案式开放进化: 从档案采样父代、变异、
评估、入档, 家谱可追溯)与 ALMA(元反思记忆设计)的思想, 不借代码。
与 DGM 的安全分界是硬的: DGM 让模型改自己的代码并执行; 本项目
永不执行模型生成的代码 —— "基因组"只有两部分, 都是已有受治理面:

1. 策略参数(meta_strategy): 检索/注入参数, 有界 + 单步限幅;
2. 提示指导段(context_evolution): 系统提示中可演化的指导小节,
   协议/安全核心不可变, 候选过投毒/高风险扫描。

闭环: 档案采样父代(按历史对照收益加权, 无档案用现行基因组) →
变异候选(参数变异 / 指导变异 / 组合变异, 确定性规则打底, 模型
建议只作限幅叠加, 结构级/代码级建议只记录不执行) → 配对对照
(参数走检索对照, 指导走同题确定性验收对照; 改了哪一维就必须
在哪一维对照, 未对照的维度不许搭车生效) → 胜出才采纳并写回
配置与提示档案, 全部候选(采纳/拒绝/回滚)进统一档案带家谱。

证据边界: 对照胜出只说明"在该任务集、该次对照下更好", 不是
通用能力提升; 档案 fitness 只是采样权重, 不是效果宣称。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import random
import uuid

from ..governance import contract as contract_mod
from . import context_evolution as ctx
from . import meta_strategy as meta

MAX_VARIANTS = 5


def genome_hash(genome: dict) -> str:
    payload = json.dumps(
        {"params": meta.clamp_strategy(genome.get("params") or {}),
         "guidance": ctx.normalize_guidance(genome.get("guidance") or "")},
        ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def current_genome(cfg, prompt_archive=None) -> dict:
    """现行基因组 = 配置里的生效策略 + 提示档案的生效指导。"""
    guidance = ""
    if prompt_archive is not None:
        guidance = prompt_archive.active_guidance()
    return {"params": meta.strategy_from_config(cfg), "guidance": guidance}


def parse_model_suggestion(text: str) -> dict | None:
    """解析模型自改建议 JSON; 只留已知参数与指导条目。

    code/structural 字段只记录条数与摘要, 永不执行、永不落为可运行
    内容 —— 这是与 DGM 开放代码自改的安全分界。"""
    if not text:
        return None
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    clean_params = {k: v for k, v in params.items() if k in meta.PARAM_BOUNDS}
    bullets_raw = data.get("bullets") or data.get("guidance_bullets") or []
    if isinstance(bullets_raw, str):
        bullets_raw = [bullets_raw]
    bullets = []
    for b in bullets_raw if isinstance(bullets_raw, list) else []:
        line = ctx.normalize_guidance(str(b)).replace("\n", " ").strip()
        if line:
            bullets.append(line[:ctx.MAX_BULLET_CHARS])
        if len(bullets) >= 4:
            break
    structural = [str(s)[:200] for s in (data.get("structural") or [])
                  if str(s).strip()][:5]
    if data.get("code"):
        # 模型给了代码: 只记录"曾建议代码级自改"这一事实, 内容不保存不执行
        structural.append("(模型建议了代码级自改, 按纪律不执行、不保存原文)")
    return {"params": clean_params, "bullets": bullets,
            "structural": structural,
            "rationale": str(data.get("rationale") or "")[:200]}


EVOLUTION_MODEL_PROMPT = """你是受控自改的元反思层。只能建议两类小步调整:
1) 检索/注入策略参数 params(min_relevance/top_k/budget_chars/type_priority_scale/relevance_weight/utility_weight);
2) 系统提示补充指导 bullets(至多 4 条, 只能补充执行习惯, 不能改安全规则)。
不要输出代码, 不要建议改安全规则或审批。只输出 JSON:
{"params": {...}, "bullets": ["..."], "structural": ["结构级建议, 只记录不执行"], "rationale": "一句话"}。信号: """


# ── 变异: 确定性规则打底, 模型建议限幅叠加 ────────────────────────
def mutate(parent: dict, meta_signals: dict | None = None,
           prompt_signals: dict | None = None,
           model_suggestion: dict | None = None,
           variants: int = 3) -> list[dict]:
    """由父代基因组生成变异候选池(参数/指导/组合三类, 去重)。

    参数变异复用 meta_strategy.propose_candidate(归因规则+单步限幅),
    指导变异复用 context_evolution.propose_candidate(delta 追加);
    模型建议分别叠加进两维, 仍受限幅与安全扫描。无变化的变异不入池,
    全池为空说明信号不足或已覆盖 —— 不硬造变异。"""
    parent_params = meta.clamp_strategy(parent.get("params") or {})
    parent_guidance = ctx.normalize_guidance(parent.get("guidance") or "")
    sug = model_suggestion or {}
    meta_cand = meta.propose_candidate(
        parent_params, meta_signals or {},
        model_suggestion={"params": sug.get("params") or {},
                          "structural": sug.get("structural") or [],
                          "rationale": sug.get("rationale") or ""}
        if sug else None)
    prompt_cand = ctx.propose_candidate(
        parent_guidance, prompt_signals or {},
        model_suggestion={"bullets": sug.get("bullets") or [],
                          "rationale": sug.get("rationale") or ""}
        if sug else None)
    pool: list[dict] = []

    def add(kind: str, params: dict, guidance: str, rationale: list[str]):
        params = meta.step_limited(parent_params, params)
        guidance = ctx.normalize_guidance(guidance)
        if params == parent_params and guidance == parent_guidance:
            return
        genome = {"params": params, "guidance": guidance}
        if any(genome_hash(v["genome"]) == genome_hash(genome) for v in pool):
            return
        pool.append({"kind": kind, "genome": genome,
                     "params_changes": {
                         k: {"from": parent_params[k], "to": params[k]}
                         for k in meta.PARAM_BOUNDS
                         if params[k] != parent_params[k]},
                     "guidance_added": prompt_cand.get("added") or []
                     if guidance != parent_guidance else [],
                     "rationale": [str(r)[:300] for r in rationale],
                     "structural_suggestions":
                         meta_cand.get("structural_suggestions") or []})

    add("combined", meta_cand["params"], prompt_cand["guidance"],
        list(meta_cand.get("rationale") or [])
        + list(prompt_cand.get("rationale") or []))
    add("params", meta_cand["params"], parent_guidance,
        list(meta_cand.get("rationale") or []))
    add("guidance", parent_params, prompt_cand["guidance"],
        list(prompt_cand.get("rationale") or []))
    return pool[:max(1, min(int(variants or 3), MAX_VARIANTS))]


# ── 配对对照: 改哪维对照哪维, 未对照不搭车 ────────────────────────
def paired_genome_eval(parent: dict, candidate: dict, *,
                       memories: list[dict] | None = None,
                       retrieval_tasks: list[dict] | None = None,
                       prompt_tasks: list[dict] | None = None,
                       prompt_runner=None,
                       namespace: str = "default") -> dict:
    """现基因组 vs 候选基因组配对对照。

    参数变了必须有检索对照(retrieval_tasks 或由记忆生成)且胜出;
    指导变了必须有提示对照(prompt_tasks+runner)且胜出; 任一已改
    维度对照不足/未胜/回归 → 整体不采纳。未改维度不参与判定。"""
    parent_params = meta.clamp_strategy(parent.get("params") or {})
    cand_params = meta.clamp_strategy(candidate.get("params") or {})
    parent_guidance = ctx.normalize_guidance(parent.get("guidance") or "")
    cand_guidance = ctx.normalize_guidance(candidate.get("guidance") or "")
    params_changed = cand_params != parent_params
    guidance_changed = cand_guidance != parent_guidance
    retrieval = None
    if params_changed:
        tasks = retrieval_tasks
        if tasks is None and memories:
            tasks = meta.tasks_from_memories(memories)
        if tasks:
            retrieval = meta.paired_retrieval_eval(
                memories or [], tasks, parent_params, cand_params,
                namespace=namespace)
    prompt = None
    if guidance_changed and prompt_tasks and prompt_runner is not None:
        prompt = ctx.paired_prompt_eval(
            prompt_tasks, parent_guidance, cand_guidance, prompt_runner)
    verdicts = []
    if params_changed:
        verdicts.append((retrieval or {}).get("verdict", "insufficient"))
    if guidance_changed:
        verdicts.append((prompt or {}).get("verdict", "insufficient"))
    if not verdicts:
        verdict = "no_change"
    elif any(v == "candidate_regresses" for v in verdicts):
        verdict = "candidate_regresses"
    elif any(v == "insufficient" for v in verdicts):
        verdict = "insufficient"
    elif all(v == "candidate_wins" for v in verdicts):
        verdict = "candidate_wins"
    else:
        verdict = "no_win"
    # fitness 只作档案采样权重: 命中/通过增益减成本涨幅, 不是效果宣称
    fitness = 0.0
    if retrieval:
        fitness += (retrieval["candidate_hits"] - retrieval["current_hits"])
        fitness -= max(0.0, retrieval.get("cost_ratio", 1.0) - 1.0)
    if prompt:
        fitness += (prompt["candidate_passed"] - prompt["current_passed"])
    return {"verdict": verdict, "params_changed": params_changed,
            "guidance_changed": guidance_changed,
            "retrieval": retrieval, "prompt": prompt,
            "fitness": round(fitness, 3)}


def decide(evaluation: dict | None) -> dict:
    if not evaluation or evaluation.get("verdict") == "insufficient":
        return {"action": "keep",
                "reason_code": contract_mod.EVOLUTION_INSUFFICIENT_EVAL}
    if evaluation["verdict"] == "candidate_wins":
        return {"action": "adopt",
                "reason_code": contract_mod.EVOLUTION_ADOPTED_PAIRED_WIN}
    if evaluation["verdict"] == "candidate_regresses":
        return {"action": "rollback",
                "reason_code": contract_mod.EVOLUTION_ROLLBACK_REGRESSION}
    if evaluation["verdict"] == "no_change":
        return {"action": "keep",
                "reason_code": contract_mod.EVOLUTION_NO_CHANGE}
    return {"action": "keep",
            "reason_code": contract_mod.EVOLUTION_REJECTED_NO_WIN}


# ── 统一档案: 家谱 + 采样 + 回滚 ──────────────────────────────────
class EvolutionArchive:
    """策略+提示统一进化档案(JSON 落数据目录, 原子写)。

    每条: id/generation/parent_id/genome/hash/mutation/rationale/
    evaluation(摘要)/fitness/action/reason_code。active_id 指向
    当前生效基因组对应的档案条目; 回滚新建条目复制目标基因组,
    历史永不删除。"""

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                return data
        except (OSError, ValueError):
            pass
        return {"active_id": "", "entries": []}

    def _save(self, data: dict) -> None:
        from ..core.fsutil import atomic_write_text
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        entries = data.get("entries", [])[-200:]
        active_id = data.get("active_id", "")
        if active_id and not any(e.get("id") == active_id for e in entries):
            active_id = ""   # 封顶裁掉生效条目时不留悬空指针
        atomic_write_text(self.path, json.dumps(
            {"active_id": active_id, "entries": entries},
            ensure_ascii=False, indent=1))

    def entries(self) -> list[dict]:
        return list(self._load()["entries"])

    def active(self) -> dict | None:
        data = self._load()
        for entry in data["entries"]:
            if entry.get("id") == data.get("active_id"):
                return entry
        return None

    def get(self, entry_id: str) -> dict | None:
        for entry in self.entries():
            if entry.get("id") == entry_id:
                return entry
        return None

    def _append(self, genome: dict, *, action: str, reason_code: str,
                parent_id: str = "", mutation: str = "",
                rationale: list | None = None,
                evaluation: dict | None = None,
                structural_suggestions: list | None = None,
                make_active: bool = False) -> dict:
        data = self._load()
        parent = next((e for e in data["entries"]
                       if e.get("id") == parent_id), None)
        generation = int((parent or {}).get("generation") or 0) + 1 \
            if parent else max(
                (int(e.get("generation") or 0) for e in data["entries"]),
                default=0) + 1
        ev = evaluation or {}
        entry = {
            "id": f"evo-{uuid.uuid4().hex[:10]}",
            "generation": generation,
            "parent_id": parent_id or "",
            "genome": {"params": meta.clamp_strategy(genome.get("params") or {}),
                       "guidance": ctx.normalize_guidance(
                           genome.get("guidance") or "")},
            "hash": genome_hash(genome),
            "mutation": mutation,
            "rationale": [str(r)[:300] for r in (rationale or [])],
            "structural_suggestions": [str(s)[:200] for s in
                                       (structural_suggestions or [])][:5],
            "evaluation": {
                "verdict": ev.get("verdict"),
                "retrieval": {k: v for k, v in
                              (ev.get("retrieval") or {}).items()
                              if k != "rows"} or None,
                "prompt": {k: v for k, v in
                           (ev.get("prompt") or {}).items()
                           if k != "rows"} or None,
            },
            "fitness": float(ev.get("fitness") or 0.0),
            "action": action, "reason_code": reason_code,
            "created_at": datetime.datetime.now().isoformat(
                timespec="seconds"),
        }
        data["entries"].append(entry)
        if make_active:
            data["active_id"] = entry["id"]
        self._save(data)
        return entry

    def sample_parent(self, rng: random.Random | None = None) -> dict | None:
        """DGM 式档案采样: 从曾采纳/回滚生效过的条目按 fitness 加权抽
        父代(探索旧分支, 不只沿最新一代); 无可采样条目返回 None。"""
        pool = [e for e in self.entries()
                if e.get("action") in ("adopt", "rollback")]
        if not pool:
            return None
        rng = rng or random.Random()
        weights = [max(0.1, 1.0 + float(e.get("fitness") or 0.0))
                   for e in pool]
        total = sum(weights)
        roll = rng.random() * total
        acc = 0.0
        for entry, w in zip(pool, weights):
            acc += w
            if roll <= acc:
                return entry
        return pool[-1]

    def lineage(self) -> list[dict]:
        """家谱摘要(界面/API): 谁生了谁、第几代、判定与 fitness。"""
        active_id = (self.active() or {}).get("id")
        return [{"id": e["id"], "generation": e.get("generation"),
                 "parent_id": e.get("parent_id", ""),
                 "mutation": e.get("mutation", ""),
                 "action": e.get("action", ""),
                 "reason_code": e.get("reason_code", ""),
                 "fitness": e.get("fitness"),
                 "active": e["id"] == active_id,
                 "created_at": e.get("created_at", ""),
                 "rationale": e.get("rationale") or []}
                for e in self.entries()]

    def previous_active(self) -> dict | None:
        """生效条目之前最近一条不同基因组的生效条目(回滚目标)。"""
        active = self.active()
        if active is None:
            return None
        seen = False
        for entry in reversed(self.entries()):
            if entry["id"] == active["id"]:
                seen = True
                continue
            if seen and entry.get("action") in ("adopt", "rollback") \
                    and entry.get("hash") != active.get("hash"):
                return entry
        return None


def archive_path(data_dir: str) -> str:
    return os.path.join(data_dir, "evolution_archive.json")


def _apply_genome(cfg, genome: dict, prompt_archive=None,
                  save_config=None, rationale: list | None = None) -> dict:
    """采纳/回滚生效: 参数写回配置, 指导写提示档案(新版本)。"""
    eff_params = meta.apply_strategy_to_config(cfg, genome.get("params") or {})
    if save_config is not None:
        save_config(cfg)
    guidance = ctx.normalize_guidance(genome.get("guidance") or "")
    if prompt_archive is not None and \
            guidance != prompt_archive.active_guidance():
        prompt_archive._append(
            guidance, action="adopt",
            reason_code=contract_mod.EVOLUTION_ADOPTED_PAIRED_WIN,
            rationale=rationale or ["统一进化档案采纳"],
            source="evolution", make_active=True)
    return {"params": eff_params, "guidance": guidance}


def run_evolution_cycle(cfg, archive: EvolutionArchive, *,
                        memories: list[dict] | None = None,
                        health: dict | None = None,
                        skipped_reasons: dict | None = None,
                        prompt_signals: dict | None = None,
                        retrieval_tasks: list[dict] | None = None,
                        prompt_tasks: list[dict] | None = None,
                        prompt_runner=None,
                        model_suggestion: dict | None = None,
                        prompt_archive=None, save_config=None,
                        variants: int = 3, seed: int | None = None,
                        parent_entry: dict | None = None) -> dict:
    """完整闭环: 采样父代 → 变异池 → 逐个配对对照 → 最优胜出才采纳。

    父代基因组与现行基因组不一致时(采样到旧分支), 对照仍以现行
    基因组为基线: 候选必须胜过现行才生效, 不能靠胜过弱父代上位。
    每个变异都入档(含被拒/未胜), 家谱完整。"""
    rng = random.Random(seed) if seed is not None else random.Random()
    current = current_genome(cfg, prompt_archive)
    sampled = parent_entry or archive.sample_parent(rng)
    parent_genome = dict(sampled["genome"]) if sampled else dict(current)
    parent_id = sampled["id"] if sampled else ""
    meta_signals = meta.collect_signals(health, skipped_reasons, memories)
    pool = mutate(parent_genome, meta_signals, prompt_signals,
                  model_suggestion=model_suggestion, variants=variants)
    # 变异相对父代限幅, 相对现行再限幅一次: 旧分支父代不能一步跳太远
    for variant in pool:
        variant["genome"]["params"] = meta.step_limited(
            current["params"], variant["genome"]["params"])
    namespace = getattr(cfg, "memory_namespace", "default")
    results = []
    best = None
    for variant in pool:
        check = ctx.validate_guidance(variant["genome"]["guidance"])
        if not check["ok"]:
            entry = archive._append(
                {"params": variant["genome"]["params"], "guidance": ""},
                action="reject",
                reason_code=contract_mod.EVOLUTION_REJECTED_UNSAFE,
                parent_id=parent_id, mutation=variant["kind"],
                rationale=variant["rationale"] + check["problems"],
                structural_suggestions=variant["structural_suggestions"])
            results.append({"variant": variant, "evaluation": None,
                            "decision": {"action": "keep", "reason_code":
                                         contract_mod.EVOLUTION_REJECTED_UNSAFE},
                            "archive_entry": entry})
            continue
        evaluation = paired_genome_eval(
            current, variant["genome"], memories=memories,
            retrieval_tasks=retrieval_tasks, prompt_tasks=prompt_tasks,
            prompt_runner=prompt_runner, namespace=namespace)
        decision = decide(evaluation)
        results.append({"variant": variant, "evaluation": evaluation,
                        "decision": decision, "archive_entry": None})
        if decision["action"] == "adopt" and (
                best is None
                or evaluation["fitness"] > best["evaluation"]["fitness"]):
            best = results[-1]
    effective = current
    for result in results:
        if result["archive_entry"] is not None:
            continue
        is_best = result is best
        action = "adopt" if is_best else "keep"
        reason = result["decision"]["reason_code"] if is_best or \
            result["decision"]["action"] != "adopt" else \
            contract_mod.EVOLUTION_REJECTED_NO_WIN
        rationale = list(result["variant"]["rationale"])
        if result["decision"]["action"] == "adopt" and not is_best:
            rationale.append("对照胜出但 fitness 非最优, 本轮不采纳(已入档)")
        result["archive_entry"] = archive._append(
            result["variant"]["genome"], action=action, reason_code=reason,
            parent_id=parent_id, mutation=result["variant"]["kind"],
            rationale=rationale, evaluation=result["evaluation"],
            structural_suggestions=result["variant"]["structural_suggestions"],
            make_active=is_best)
    if best is not None:
        effective = _apply_genome(
            cfg, best["variant"]["genome"], prompt_archive=prompt_archive,
            save_config=save_config,
            rationale=best["variant"]["rationale"])
    if not pool:
        entry = archive._append(
            current, action="keep",
            reason_code=contract_mod.EVOLUTION_NO_CHANGE,
            parent_id=parent_id, mutation="none",
            rationale=["信号不足或现行基因组已覆盖信号, 无变异候选"])
        results.append({"variant": None, "evaluation": None,
                        "decision": {"action": "keep", "reason_code":
                                     contract_mod.EVOLUTION_NO_CHANGE},
                        "archive_entry": entry})
    decision = best["decision"] if best else (
        results[0]["decision"] if results else
        {"action": "keep", "reason_code": contract_mod.EVOLUTION_NO_CHANGE})
    try:
        from ..core.logsys import log_event
        log_event("evolution", "INFO",
                  f"统一进化判定 {decision['action']} "
                  f"({decision['reason_code']}), 变异 {len(pool)} 个",
                  code=decision["reason_code"],
                  context={"variants": len(pool), "parent_id": parent_id})
    except Exception:
        pass
    return {"current": current, "parent_id": parent_id,
            "parent_genome": parent_genome, "variants": results,
            "decision": decision, "effective": effective,
            "adopted_entry": best["archive_entry"] if best else None}


def rollback_evolution(cfg, archive: EvolutionArchive, *,
                       prompt_archive=None, save_config=None) -> dict:
    """回滚到上一生效基因组(新建档案条目, 历史保留); 无目标抛错。"""
    target = archive.previous_active()
    if target is None:
        raise ValueError("没有可回滚的上一代生效基因组")
    effective = _apply_genome(
        cfg, target["genome"], prompt_archive=prompt_archive,
        save_config=save_config, rationale=["手动回滚到上一代生效基因组"])
    entry = archive._append(
        target["genome"], action="rollback",
        reason_code=contract_mod.EVOLUTION_ROLLBACK_REGRESSION,
        parent_id=target["id"], mutation="rollback",
        rationale=["手动回滚到上一代生效基因组"], make_active=True)
    return {"rolled_back": True, "archive_entry": entry,
            "effective": effective}

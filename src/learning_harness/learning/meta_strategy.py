# -*- coding: utf-8 -*-
"""meta_strategy — ALMA 式元学习记忆设计的受治理最小版(0.16.0)。

借 ALMA(arXiv 2602.07755, Apache-2.0)的思想, 不借代码:
ALMA 让元 Agent 搜索"可执行代码形式"的记忆设计(schema/检索/更新),
设计进档案、采样反思、评估后入档。本项目把同一闭环收进学习合同治理:

1. 策略候选: 元反思读记忆使用信号与失败归因(未注入/注入未遵循/部分遵循),
   提出参数级策略改进(相关性阈值/top-k/注入预算/类型权重/排序权重)。
   结构级建议(schema 变更等)只记录进档案, 永不自动改代码 ——
   不执行任何模型生成的代码, 这是与 ALMA 的安全分界。
2. 合同验证: 候选必须经配对对照(现策略 vs 候选策略, 同一任务集)胜出
   才生效; 无对照不生效, 回归自动回滚到上一策略; 全程 reason code 审计。
3. 设计档案: 每次候选存档(参数/评估/归因/父策略), 可采样复用,
   界面学习情况页可见策略演进。

参数全部有界且单步限幅: 元反思(哪怕来自模型建议)也只能小步调参,
动不了准入安全条款(证据/范围/风险), 与 governance/tuning 同一纪律。
"""
from __future__ import annotations

import datetime
import json
import os
import random
import uuid

# 策略参数边界: (下限, 上限, 单步最大变化)
PARAM_BOUNDS = {
    "min_relevance": (0.30, 0.65, 0.05),        # 选择性检索阈值
    "top_k": (1, 8, 1),                          # 单次最多注入条数
    "budget_chars": (1000, 6000, 500),           # 注入字符预算
    "type_priority_scale": (0.5, 2.0, 0.25),     # 类型权重(惯例/偏好优先程度)
    "relevance_weight": (0.35, 0.75, 0.05),      # 排序中相关性权重
    "utility_weight": (0.0, 0.15, 0.03),         # 排序中历史效用权重
}
INT_PARAMS = frozenset({"top_k", "budget_chars"})

DEFAULT_STRATEGY = {
    "min_relevance": 0.45,
    "top_k": 5,
    "budget_chars": 3000,
    "type_priority_scale": 1.0,
    "relevance_weight": 0.55,
    "utility_weight": 0.06,
}

MIN_SAMPLE = 8           # 信号样本不足不提候选(证据不足不奖惩)
META_PROPOSED = "META_CANDIDATE_PROPOSED"
META_ADOPTED = "META_ADOPTED_PAIRED_WIN"
META_REJECTED = "META_REJECTED_NO_WIN"
META_ROLLBACK = "META_ROLLBACK_REGRESSION"
META_INSUFFICIENT = "META_INSUFFICIENT_SAMPLE"
META_NO_CHANGE = "META_NO_CHANGE_NEEDED"


def _cast(key: str, value) -> float | int:
    lo, hi, _ = PARAM_BOUNDS[key]
    v = max(lo, min(hi, float(value)))
    return int(round(v)) if key in INT_PARAMS else round(v, 4)


def clamp_strategy(params: dict | None, base: dict | None = None) -> dict:
    """只保留已知参数并钳制到边界; 缺失项用 base/默认补齐。"""
    out = dict(DEFAULT_STRATEGY)
    if base:
        out.update({k: base[k] for k in PARAM_BOUNDS if k in base})
    for key in PARAM_BOUNDS:
        if params and key in params and params[key] is not None:
            try:
                out[key] = _cast(key, params[key])
            except (TypeError, ValueError):
                pass  # 坏值忽略, 不让元反思的脏输出拖垮检索(fail closed 到现值)
        else:
            out[key] = _cast(key, out[key])
    return out


def step_limited(current: dict, proposed: dict) -> dict:
    """单步限幅: 每个参数至多变化 PARAM_BOUNDS 的步长, 再钳制边界。"""
    cur = clamp_strategy(current)
    out = dict(cur)
    for key, (_, _, step) in PARAM_BOUNDS.items():
        if key in (proposed or {}):
            try:
                want = float(proposed[key])
            except (TypeError, ValueError):
                continue
            delta = max(-step, min(step, want - float(cur[key])))
            out[key] = _cast(key, float(cur[key]) + delta)
    return out


def strategy_from_config(cfg) -> dict:
    """现行策略 = 配置默认值叠加已生效的 memory_strategy(元学习采纳结果)。"""
    base = {
        "min_relevance": getattr(cfg, "memory_min_relevance", 0.45),
        "top_k": getattr(cfg, "memory_top_k", 5),
        "budget_chars": getattr(cfg, "memory_budget_chars", 3000),
    }
    return clamp_strategy(getattr(cfg, "memory_strategy", None) or {}, base=base)


def apply_strategy_to_config(cfg, strategy: dict) -> dict:
    """把采纳的策略写回配置对象(调用方负责 save); 返回生效策略。"""
    eff = clamp_strategy(strategy)
    cfg.memory_strategy = dict(eff)
    cfg.memory_min_relevance = eff["min_relevance"]
    cfg.memory_top_k = eff["top_k"]
    cfg.memory_budget_chars = eff["budget_chars"]
    return eff


# ── 失败归因与信号 ────────────────────────────────────────────────
def collect_signals(health: dict | None = None,
                    skipped_reasons: dict | None = None,
                    memories: list[dict] | None = None) -> dict:
    """把健康指标/检索跳过原因/记忆效用归一成元反思信号。

    归因口径与惯例迁移实验一致: 未注入(相关记忆没被选上)、
    注入未遵循(注入了但仍回归)、部分遵循(注入后有成功也有回归)。
    """
    health = health or {}
    skipped = dict(skipped_reasons or {})
    not_injected = sum(int(skipped.get(r) or 0) for r in
                       ("low_relevance", "top_k", "budget", "scope_mismatch"))
    injected_not_followed = 0
    partial = 0
    verified = 0
    for m in memories or []:
        reg = int(m.get("regression_count") or 0)
        ok = int(m.get("verified_outcomes") or 0)
        verified += ok
        if reg and not ok:
            injected_not_followed += reg
        elif reg and ok:
            partial += reg
    injected = int(health.get("injections_total") or 0)
    sample = not_injected + injected_not_followed + partial + verified + injected
    return {
        "not_injected": not_injected,
        "injected_not_followed": injected_not_followed,
        "partial": partial,
        "verified": verified,
        "injections_total": injected,
        "injection_verified_rate": health.get("injection_verified_rate"),
        "skipped_reasons": skipped,
        "sample": sample,
    }


def propose_candidate(current: dict, signals: dict,
                      model_suggestion: dict | None = None,
                      parent_id: str = "") -> dict:
    """元反思 → 策略候选。确定性规则打底, 模型建议只作限幅内的叠加。

    规则(小步, 与失败归因对应):
    - 未注入占主导 → 阈值 -0.05 且 top_k +1(让相关记忆进得来)
    - 注入未遵循占主导 → 类型权重 +0.25 且 top_k -1(惯例更醒目、少干扰)
    - 部分遵循多 → 预算 +500(条目被截断可能只看到一半)
    - 预算/top_k 跳过占未注入大头 → 预算 +500(而不是降阈值放水)
    结构级建议(model_suggestion.structural)只记录, 不自动执行。
    """
    cur = clamp_strategy(current)
    structural = []
    if model_suggestion:
        raw = model_suggestion.get("structural") or []
        structural = [str(s)[:200] for s in raw if str(s).strip()][:5]
    sample = int(signals.get("sample") or 0)
    if sample < MIN_SAMPLE:
        return {"params": dict(cur), "changes": {}, "parent_id": parent_id,
                "rationale": [f"信号样本 {sample} < {MIN_SAMPLE}, 不提候选"],
                "structural_suggestions": structural,
                "reason_code": META_INSUFFICIENT, "signals": signals}
    ni = int(signals.get("not_injected") or 0)
    inf = int(signals.get("injected_not_followed") or 0)
    part = int(signals.get("partial") or 0)
    skipped = signals.get("skipped_reasons") or {}
    budget_skips = int(skipped.get("budget") or 0) + int(skipped.get("top_k") or 0)
    proposed = dict(cur)
    rationale: list[str] = []
    if ni > inf and ni >= 3:
        if budget_skips * 2 >= ni:
            proposed["budget_chars"] = cur["budget_chars"] + 500
            rationale.append(f"未注入 {ni} 次多因预算/top_k 截断, 注入预算 +500")
        else:
            proposed["min_relevance"] = cur["min_relevance"] - 0.05
            proposed["top_k"] = cur["top_k"] + 1
            rationale.append(f"未注入 {ni} 次占主导, 阈值 -0.05 且 top_k +1")
    if inf > ni and inf >= 2:
        proposed["type_priority_scale"] = cur["type_priority_scale"] + 0.25
        proposed["top_k"] = cur["top_k"] - 1
        rationale.append(f"注入未遵循 {inf} 次占主导, 类型权重 +0.25 且 top_k -1 减少干扰")
    if part >= 2 and part >= inf:
        proposed["budget_chars"] = cur["budget_chars"] + 500
        rationale.append(f"部分遵循 {part} 次, 注入预算 +500 避免条目截断")
    if model_suggestion:
        params = model_suggestion.get("params") or {}
        if isinstance(params, dict) and params:
            merged = step_limited(proposed, params)
            if merged != proposed:
                rationale.append("叠加模型元反思建议(已限幅钳制)")
            proposed = merged
        note = str(model_suggestion.get("rationale") or "").strip()
        if note:
            rationale.append(f"模型反思: {note[:200]}")
    proposed = step_limited(cur, proposed)
    changes = {k: {"from": cur[k], "to": proposed[k]}
               for k in PARAM_BOUNDS if proposed[k] != cur[k]}
    if not changes:
        rationale.append("信号在健康区间或已达参数边界, 无需调整")
    return {"params": proposed, "changes": changes, "parent_id": parent_id,
            "rationale": rationale, "structural_suggestions": structural,
            "reason_code": META_PROPOSED if changes else META_NO_CHANGE,
            "signals": signals}


def parse_model_suggestion(text: str) -> dict | None:
    """解析模型元反思的 JSON 输出; 解析失败返回 None(确定性规则照常)。"""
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
    # 只留已知参数, 其余一律丢弃 —— 模型输出是不可信输入
    clean = {k: v for k, v in params.items() if k in PARAM_BOUNDS}
    return {"params": clean,
            "structural": data.get("structural") or [],
            "rationale": str(data.get("rationale") or "")[:200]}


META_PROMPT = """你是记忆系统的元反思层。只根据下面的使用信号, 建议检索/注入策略的参数微调。
可用参数(只能小步调整): min_relevance(0.30-0.65) top_k(1-8) budget_chars(1000-6000)
type_priority_scale(0.5-2.0) relevance_weight(0.35-0.75) utility_weight(0-0.15)。
只输出 JSON: {"params": {...}, "structural": ["结构级建议, 只记录不执行"], "rationale": "一句话"}
不要输出代码, 不要建议改安全规则。信号: """


# ── 配对对照评估 ──────────────────────────────────────────────────
class _StubRepo:
    """配对评估用的只读记忆仓库: 注入照常, 不累加 usage(冻结状态)。"""

    def __init__(self, items):
        self._items = list(items)

    def list_items(self, status=None):
        if status is None:
            return list(self._items)
        return [i for i in self._items if i.get("status") == status]

    def bump_usage(self, item_id):  # pragma: no cover - record_usage=False 不调用
        pass

    def search_fts(self, query):
        return []


def _retriever_for(items, strategy: dict, namespace: str = "default"):
    from ..memory.retriever import Retriever
    s = clamp_strategy(strategy)
    return Retriever(_StubRepo(items), None,
                     min_relevance=s["min_relevance"], top_k=s["top_k"],
                     namespace=namespace, embedding_mode="hash",
                     type_priority_scale=s["type_priority_scale"],
                     relevance_weight=s["relevance_weight"],
                     utility_weight=s["utility_weight"])


def paired_retrieval_eval(items: list[dict], tasks: list[dict],
                          current: dict, candidate: dict,
                          namespace: str = "default") -> dict:
    """配对对照: 同一任务集, 现策略 vs 候选策略的检索质量。

    tasks: [{goal, task_type?, expected_ids: [...]}]。逐任务判定期望记忆
    是否被注入(命中), 并记录注入字符成本。候选必须命中数严格更多,
    且成本涨幅不超过 25%, 才算胜出 —— 无对照/打平不生效。
    """
    cur_s, cand_s = clamp_strategy(current), clamp_strategy(candidate)
    cur_r = _retriever_for(items, cur_s, namespace)
    cand_r = _retriever_for(items, cand_s, namespace)
    rows = []
    cur_hits = cand_hits = cur_chars = cand_chars = 0
    wins = losses = ties = 0
    for task in tasks:
        expected = set(task.get("expected_ids") or [])
        goal = str(task.get("goal") or "")
        task_type = task.get("task_type")
        cur_out = cur_r.retrieve(goal, task_type, cur_s["budget_chars"],
                                 record_usage=False)
        cand_out = cand_r.retrieve(goal, task_type, cand_s["budget_chars"],
                                   record_usage=False)
        cur_ids = {i["id"] for i in cur_out["injected"]}
        cand_ids = {i["id"] for i in cand_out["injected"]}
        ch, kh = len(expected & cur_ids), len(expected & cand_ids)
        cur_hits += ch; cand_hits += kh
        cur_chars += cur_out.get("budget_used", 0)
        cand_chars += cand_out.get("budget_used", 0)
        if kh > ch:
            wins += 1
        elif kh < ch:
            losses += 1
        else:
            ties += 1
        rows.append({"goal": goal[:120], "expected": sorted(expected),
                     "current_hits": ch, "candidate_hits": kh,
                     "current_injected": sorted(cur_ids),
                     "candidate_injected": sorted(cand_ids)})
    n = len(tasks)
    cost_ratio = (cand_chars / cur_chars) if cur_chars else 1.0
    verdict = "insufficient"
    if n >= 3:
        if cand_hits > cur_hits and losses == 0 and cost_ratio <= 1.25:
            verdict = "candidate_wins"
        elif cand_hits < cur_hits:
            verdict = "candidate_regresses"
        else:
            verdict = "no_win"
    return {
        "tasks": n, "current_hits": cur_hits, "candidate_hits": cand_hits,
        "wins": wins, "losses": losses, "ties": ties,
        "current_chars": cur_chars, "candidate_chars": cand_chars,
        "cost_ratio": round(cost_ratio, 3), "verdict": verdict, "rows": rows,
    }


def decide(candidate: dict, evaluation: dict | None) -> dict:
    """合同判定: 无对照不生效; 胜出采纳; 回归拒绝并保留现策略(回滚点)。"""
    if not candidate.get("changes"):
        return {"action": "keep", "reason_code": candidate.get(
            "reason_code", META_NO_CHANGE)}
    if not evaluation or evaluation.get("verdict") == "insufficient":
        return {"action": "keep", "reason_code": META_INSUFFICIENT}
    if evaluation["verdict"] == "candidate_wins":
        return {"action": "adopt", "reason_code": META_ADOPTED}
    if evaluation["verdict"] == "candidate_regresses":
        return {"action": "rollback", "reason_code": META_ROLLBACK}
    return {"action": "keep", "reason_code": META_REJECTED}


def tasks_from_memories(memories: list[dict], limit: int = 40) -> list[dict]:
    """由现有记忆生成对照任务: 用其关键词/标题作目标, 期望命中自身。
    这是检索自洽性对照(策略改动是否让该找到的记忆找不到了), 不是效果宣称。"""
    tasks = []
    for m in memories:
        if m.get("status") not in ("active", "monitored"):
            continue
        scope = m.get("scope") or {}
        keywords = [str(k) for k in (scope.get("keywords") or []) if str(k).strip()]
        goal = " ".join(keywords) if keywords else str(m.get("title") or "")
        if not goal.strip():
            continue
        tasks.append({"goal": goal, "task_type": scope.get("task_type"),
                      "expected_ids": [m["id"]]})
        if len(tasks) >= limit:
            break
    return tasks


# ── 设计档案 ──────────────────────────────────────────────────────
class MetaArchive:
    """策略设计档案(ALMA archive 的受治理版): JSON 落数据目录, 原子写。

    每条: id/时间/父策略/参数/变更/归因信号/评估/判定/reason_code。
    档案在配置区(data_dir), 不在工作文件夹, 策略变更不经工作区工具。
    """

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, entries: list[dict]) -> None:
        from ..core.fsutil import atomic_write_text
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        atomic_write_text(self.path, json.dumps(entries, ensure_ascii=False,
                                                indent=1))

    def list(self) -> list[dict]:
        return self._load()

    def add(self, candidate: dict, evaluation: dict | None,
            decision: dict, current: dict) -> dict:
        entries = self._load()
        entry = {
            "id": f"meta-{uuid.uuid4().hex[:10]}",
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "parent_id": candidate.get("parent_id", ""),
            "previous_params": clamp_strategy(current),
            "params": clamp_strategy(candidate.get("params") or {}),
            "changes": candidate.get("changes") or {},
            "rationale": candidate.get("rationale") or [],
            "structural_suggestions": candidate.get(
                "structural_suggestions") or [],
            "signals": candidate.get("signals") or {},
            "evaluation": {k: v for k, v in (evaluation or {}).items()
                           if k != "rows"},
            "action": decision.get("action", "keep"),
            "reason_code": decision.get("reason_code", ""),
        }
        entries.append(entry)
        self._save(entries[-200:])   # 档案封顶, 防无限增长
        return entry

    def last_adopted(self) -> dict | None:
        for entry in reversed(self._load()):
            if entry.get("action") == "adopt":
                return entry
        return None

    def sample(self, n: int = 3, rng: random.Random | None = None) -> list[dict]:
        """采样复用(ALMA archive sampling): 按评估命中差加权抽历史设计,
        供下一轮元反思参考父策略; 无档案返回空。"""
        entries = [e for e in self._load() if e.get("changes")]
        if not entries:
            return []
        rng = rng or random.Random()
        weights = []
        for e in entries:
            ev = e.get("evaluation") or {}
            gain = int(ev.get("candidate_hits") or 0) - int(
                ev.get("current_hits") or 0)
            weights.append(max(0.1, 1.0 + gain))
        picked: list[dict] = []
        pool = list(zip(entries, weights))
        while pool and len(picked) < n:
            total = sum(w for _, w in pool)
            roll = rng.random() * total
            acc = 0.0
            for i, (entry, w) in enumerate(pool):
                acc += w
                if roll <= acc:
                    picked.append(entry)
                    pool.pop(i)
                    break
        return picked

    def evolution(self) -> list[dict]:
        """界面策略演进: 时间序的判定与参数摘要(人话由界面拼)。"""
        out = []
        for e in self._load():
            ev = e.get("evaluation") or {}
            out.append({
                "id": e["id"], "created_at": e.get("created_at", ""),
                "action": e.get("action", ""), "reason_code": e.get(
                    "reason_code", ""),
                "changes": e.get("changes") or {},
                "rationale": e.get("rationale") or [],
                "current_hits": ev.get("current_hits"),
                "candidate_hits": ev.get("candidate_hits"),
                "tasks": ev.get("tasks"),
            })
        return out


def archive_path(data_dir: str) -> str:
    return os.path.join(data_dir, "meta_archive.json")


def run_meta_cycle(cfg, memories: list[dict], health: dict | None = None,
                   skipped_reasons: dict | None = None,
                   tasks: list[dict] | None = None,
                   model_suggestion: dict | None = None,
                   archive: MetaArchive | None = None,
                   save_config=None) -> dict:
    """完整闭环: 归因 → 候选 → 配对对照 → 判定 → 档案 → (胜出才)生效。

    save_config: callable(cfg) 持久化配置; 不传则只改内存对象。
    返回人话可读的结果 dict; 无对照胜出绝不改现行策略。
    """
    current = strategy_from_config(cfg)
    signals = collect_signals(health, skipped_reasons, memories)
    parent_id = ""
    if archive is not None:
        sampled = archive.sample(1)
        if sampled:
            parent_id = sampled[0]["id"]
    candidate = propose_candidate(current, signals,
                                  model_suggestion=model_suggestion,
                                  parent_id=parent_id)
    evaluation = None
    if candidate["changes"]:
        eval_tasks = tasks if tasks is not None else tasks_from_memories(memories)
        if eval_tasks:
            evaluation = paired_retrieval_eval(
                memories, eval_tasks, current, candidate["params"],
                namespace=getattr(cfg, "memory_namespace", "default"))
    decision = decide(candidate, evaluation)
    entry = None
    if archive is not None:
        entry = archive.add(candidate, evaluation, decision, current)
    effective = current
    if decision["action"] == "adopt":
        effective = apply_strategy_to_config(cfg, candidate["params"])
        if save_config is not None:
            save_config(cfg)
    try:
        from ..core.logsys import log_event
        log_event("meta", "INFO",
                  f"元策略判定 {decision['action']} ({decision['reason_code']})",
                  code=decision["reason_code"],
                  context={"changes": candidate["changes"]})
    except Exception:
        pass
    return {
        "current": current, "candidate": candidate, "evaluation": evaluation,
        "decision": decision, "effective": effective,
        "archive_entry": entry, "signals": signals,
    }

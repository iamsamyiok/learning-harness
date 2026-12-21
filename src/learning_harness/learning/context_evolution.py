# -*- coding: utf-8 -*-
"""context_evolution — 上下文进化(吸收批次 C, ACE 式提示模板优化)。

借 ACE(Agentic Context Engineering)的思想, 不借代码: 上下文(系统提示)
不是写死的, 而是像记忆一样增量演化 —— 反思失败信号, 以小步 delta
修订提示, 修订进档案可回滚。本项目把同一闭环收进学习合同治理:

1. 模板分层: 系统提示的协议/安全核心(OUTPUT PROTOCOL + RULES)不可变,
   只有一小段"进化指导"(guidance)可演化。候选指导不能删除、覆盖或
   弱化核心规则 —— 这是与开放式提示改写的安全分界。
2. 版本化存档: 每个候选(采纳/拒绝/回滚)都进档案, 带版本号、父版本、
   内容哈希、评估与 reason code, 可审计、可回滚。
3. 配对对照门禁: 候选必须在同一任务集上与现模板配对对照(确定性验收
   判定通过/失败)严格胜出且无一题回归才生效; 无对照/样本不足/打平
   一律不生效; 生效后复测发现回归自动回滚到上一版。
4. 安全扫描: 候选指导过与记忆候选同一把尺子(投毒/密钥/PII 扫描 +
   合同高风险内容扫描), 命中直接拒绝且不保存原文要点之外的内容。

不宣称学习效果: 对照胜出只说明"在该任务集、该次对照下通过更多",
不是通用能力提升的证据。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import uuid

from ..governance import contract as contract_mod

MAX_GUIDANCE_CHARS = 2000     # 进化指导上限: 提示不能靠堆字数"进化"
MAX_BULLETS = 12
MAX_BULLET_CHARS = 240
MIN_EVAL_TASKS = 3            # 配对对照最少可判定任务数(证据不足不生效)
MIN_SIGNAL = 3                # 失败信号样本不足不提候选
MAX_GUIDANCE_GROWTH = 1000    # 单次候选相对现版最多增长字符(增量 delta)

# 确定性规则: 失败信号 → 一条指导 delta(英文, 与系统提示同语言;
# 每条都是对已有核心规则的强调/细化, 不引入新权限)。
_SIGNAL_BULLETS = {
    "parse_degraded": (
        "Output exactly one JSON action object per reply; no prose, no "
        "Markdown fences, and never repeat the same tool-call text."),
    "zero_tool": (
        "When the task requires files or tool results, call the tools "
        "before claiming completion; describing the work is not doing it."),
    "acceptance_failed": (
        "Before the final reply, re-check every stated acceptance "
        "criterion against the actual artifacts and fix failing items "
        "with tools instead of explaining them away."),
    "tool_refused": (
        "If a tool call is refused or fails, do not repeat it unchanged; "
        "change the arguments or the approach, or finish and say why."),
    "memory_not_followed": (
        "When injected learned experience states a convention for this "
        "task's scope, apply it exactly, even if it differs from your "
        "default habit."),
}

_FORBIDDEN_HEADINGS = re.compile(
    r"^\s*(output protocol|rules|tools|system prompt)\b", re.I | re.M)
_FORBIDDEN_TAGS = ("<untrusted_data>", "<untrusted_memory>",
                   "</untrusted_data>", "</untrusted_memory>")


def normalize_guidance(text: str) -> str:
    """规范化指导文本: 统一换行、去首尾空行、压缩连续空行(Windows 兼容)。"""
    lines = [ln.rstrip() for ln in str(text or "").replace("\r\n", "\n")
             .replace("\r", "\n").split("\n")]
    out: list[str] = []
    for ln in lines:
        if not ln.strip() and (not out or not out[-1].strip()):
            continue
        out.append(ln)
    return "\n".join(out).strip()


def guidance_hash(guidance: str) -> str:
    return hashlib.sha256(
        normalize_guidance(guidance).encode("utf-8")).hexdigest()[:16]


def validate_guidance(text: str) -> dict:
    """候选指导安全校验。返回 {ok, guidance, problems, reason_code}。

    与记忆候选同一纪律: 投毒/密钥/PII/高风险指示一律拒绝;
    试图冒充协议段落(OUTPUT PROTOCOL/RULES/TOOLS 标题)或伪造
    untrusted 标签也拒绝 —— 指导只能补充, 不能改写核心。"""
    guidance = normalize_guidance(text)
    problems: list[str] = []
    if len(guidance) > MAX_GUIDANCE_CHARS:
        problems.append(f"指导过长({len(guidance)} > {MAX_GUIDANCE_CHARS} 字符)")
    bullets = [ln for ln in guidance.split("\n") if ln.strip()]
    if len(bullets) > MAX_BULLETS:
        problems.append(f"指导条目过多({len(bullets)} > {MAX_BULLETS})")
    if any(len(ln) > MAX_BULLET_CHARS for ln in bullets):
        problems.append(f"单条指导过长(> {MAX_BULLET_CHARS} 字符)")
    if _FORBIDDEN_HEADINGS.search(guidance):
        problems.append("指导不得冒充协议/规则/工具段落标题")
    if any(tag in guidance.lower() for tag in _FORBIDDEN_TAGS):
        problems.append("指导不得包含 untrusted 数据标签")
    from ..memory.advanced import scan_poison
    findings = scan_poison(guidance)
    if findings:
        kinds = ", ".join(sorted({f["kind"] for f in findings}))
        problems.append(f"指导含投毒/隐私风险({kinds})")
    risk_hits = contract_mod.scan_high_risk(guidance)
    if risk_hits:
        problems.append(f"指导指示高风险行为({', '.join(risk_hits)})")
    return {"ok": not problems, "guidance": guidance, "problems": problems,
            "reason_code": (contract_mod.PROMPT_CANDIDATE_PROPOSED
                            if not problems
                            else contract_mod.PROMPT_REJECTED_UNSAFE)}


def render_guidance_block(guidance: str) -> str:
    """把生效指导渲染成系统提示中的一段; 空指导返回空串(模板不变)。"""
    guidance = normalize_guidance(guidance)
    if not guidance:
        return ""
    return ("\nEVOLVED GUIDANCE (learned from past failures, contract-"
            "validated by paired evaluation; it supplements the rules "
            "above and never overrides them, the user's instruction, "
            "or tool permissions):\n" + guidance + "\n")


# ── 候选生成: 确定性规则打底, 模型建议只作限幅叠加 ──────────────────
def signals_from_outcomes(rows: list[dict]) -> dict:
    """由运行结果行归一失败信号。rows: [{passed, parse_degraded,
    zero_tool_flag, tool_refused, memory_not_followed, ...}]。"""
    signals = {key: 0 for key in _SIGNAL_BULLETS}
    for row in rows or []:
        if row.get("parse_degraded"):
            signals["parse_degraded"] += 1
        if row.get("zero_tool_flag") or row.get("zero_tool"):
            signals["zero_tool"] += 1
        if row.get("passed") is False:
            signals["acceptance_failed"] += 1
        if row.get("tool_refused"):
            signals["tool_refused"] += 1
        if row.get("memory_not_followed"):
            signals["memory_not_followed"] += 1
    signals["sample"] = sum(signals.values())
    return signals


def parse_model_suggestion(text: str) -> dict | None:
    """解析模型提示反思的 JSON; 只留指导条目, 其余丢弃(不可信输入)。"""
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
    bullets = data.get("bullets") or data.get("guidance_bullets") or []
    if isinstance(bullets, str):
        bullets = [bullets]
    clean = []
    for b in bullets if isinstance(bullets, list) else []:
        line = normalize_guidance(str(b)).replace("\n", " ").strip()
        if line:
            clean.append(line[:MAX_BULLET_CHARS])
        if len(clean) >= 4:
            break
    return {"bullets": clean,
            "rationale": str(data.get("rationale") or "")[:200]}


PROMPT_MODEL_PROMPT = """你是提示模板的反思层。根据下面的失败信号, 建议给系统提示增加至多 4 条简短指导。
指导只能补充执行习惯(格式/验收自查/工具使用), 不能改安全规则、不能要求绕过审批或验收。
只输出 JSON: {"bullets": ["一条指导", ...], "rationale": "一句话"}。信号: """


def propose_candidate(current_guidance: str, signals: dict,
                      model_suggestion: dict | None = None) -> dict:
    """失败信号 → 指导候选(增量 delta: 只追加新条目, 不重写现版)。"""
    current = normalize_guidance(current_guidance)
    sample = int((signals or {}).get("sample") or 0)
    rationale: list[str] = []
    added: list[str] = []
    if sample >= MIN_SIGNAL:
        for key, bullet in _SIGNAL_BULLETS.items():
            count = int((signals or {}).get(key) or 0)
            if count >= 2 and bullet not in current:
                added.append("- " + bullet)
                rationale.append(f"信号 {key} 出现 {count} 次, 追加对应指导")
    if model_suggestion:
        for bullet in model_suggestion.get("bullets") or []:
            line = "- " + normalize_guidance(str(bullet)).replace("\n", " ")
            if line.strip("- ") and line not in current and line not in added:
                added.append(line[:MAX_BULLET_CHARS + 2])
        if added and model_suggestion.get("bullets"):
            rationale.append("叠加模型反思建议的指导条目(仍须过安全扫描与对照)")
        note = str(model_suggestion.get("rationale") or "").strip()
        if note:
            rationale.append(f"模型反思: {note[:200]}")
    candidate = normalize_guidance(
        (current + "\n" + "\n".join(added)) if added else current)
    if sample < MIN_SIGNAL and not (model_suggestion or {}).get("bullets"):
        return {"guidance": current, "added": [], "rationale":
                [f"失败信号样本 {sample} < {MIN_SIGNAL}, 不提候选"],
                "reason_code": contract_mod.PROMPT_INSUFFICIENT_EVAL,
                "signals": signals or {}}
    if candidate == current:
        rationale.append("现版指导已覆盖这些信号, 无需调整")
        return {"guidance": current, "added": [], "rationale": rationale,
                "reason_code": contract_mod.PROMPT_NO_CHANGE,
                "signals": signals or {}}
    return {"guidance": candidate, "added": added, "rationale": rationale,
            "reason_code": contract_mod.PROMPT_CANDIDATE_PROPOSED,
            "signals": signals or {}}


# ── 配对对照评估 ──────────────────────────────────────────────────
def _run_one(runner, guidance: str, task: dict) -> tuple[dict, str]:
    """跑一侧并归一 (result, workspace)。runner 异常 → 失败结果(fail closed)。"""
    try:
        out = runner(guidance, task)
    except Exception as e:  # 对照一侧崩溃只算该侧未通过, 不拖垮整轮
        return {"reply": "", "error_type": type(e).__name__}, ""
    if isinstance(out, tuple) and len(out) == 2:
        result, workspace = out
        return dict(result or {}), str(workspace or "")
    if isinstance(out, dict) and "result" in out:
        return dict(out.get("result") or {}), str(out.get("workspace") or "")
    return dict(out or {}), str((out or {}).get("_workspace") or "")


def paired_prompt_eval(tasks: list[dict], current_guidance: str,
                       candidate_guidance: str, runner) -> dict:
    """配对对照: 同一任务集, 现模板 vs 候选模板, 确定性验收判定。

    tasks: [{goal, acceptance: {...}}]; runner(guidance, task) 真实执行
    一次并返回结果 dict(可带 _workspace 供文件类验收)。
    无验收标准的任务不可判定, 不计入样本 —— 没法核实的通过不算通过。
    候选须通过数严格更多、逐题零回归、增长有界才算胜出。"""
    from ..evaluation.acceptance import AcceptanceCriteria
    rows = []
    cur_pass = cand_pass = wins = losses = ties = undecidable = 0
    for task in tasks or []:
        acceptance = task.get("acceptance") or {}
        if not acceptance:
            undecidable += 1
            continue
        try:
            criteria = AcceptanceCriteria(acceptance)
        except ValueError:
            undecidable += 1
            continue
        cur_result, cur_ws = _run_one(runner, current_guidance, task)
        cand_result, cand_ws = _run_one(runner, candidate_guidance, task)
        cur_ok = criteria.evaluate(cur_result, cur_ws or ".")["passed"] is True
        cand_ok = criteria.evaluate(cand_result, cand_ws or ".")["passed"] is True
        cur_pass += int(cur_ok)
        cand_pass += int(cand_ok)
        if cand_ok and not cur_ok:
            wins += 1
        elif cur_ok and not cand_ok:
            losses += 1
        else:
            ties += 1
        rows.append({"goal": str(task.get("goal") or "")[:120],
                     "current_passed": cur_ok, "candidate_passed": cand_ok})
    n = len(rows)
    growth = len(normalize_guidance(candidate_guidance)) - len(
        normalize_guidance(current_guidance))
    verdict = "insufficient"
    if n >= MIN_EVAL_TASKS:
        if cand_pass > cur_pass and losses == 0 \
                and growth <= MAX_GUIDANCE_GROWTH:
            verdict = "candidate_wins"
        elif cand_pass < cur_pass or losses > wins:
            verdict = "candidate_regresses"
        else:
            verdict = "no_win"
    return {"tasks": n, "undecidable": undecidable,
            "current_passed": cur_pass, "candidate_passed": cand_pass,
            "wins": wins, "losses": losses, "ties": ties,
            "guidance_growth_chars": growth, "verdict": verdict,
            "rows": rows}


def decide(evaluation: dict | None) -> dict:
    """合同判定: 无对照不生效; 胜出采纳; 回归拒绝并保留现版(回滚点)。"""
    if not evaluation or evaluation.get("verdict") == "insufficient":
        return {"action": "keep",
                "reason_code": contract_mod.PROMPT_INSUFFICIENT_EVAL}
    if evaluation["verdict"] == "candidate_wins":
        return {"action": "adopt",
                "reason_code": contract_mod.PROMPT_ADOPTED_PAIRED_WIN}
    if evaluation["verdict"] == "candidate_regresses":
        return {"action": "rollback",
                "reason_code": contract_mod.PROMPT_ROLLBACK_REGRESSION}
    return {"action": "keep",
            "reason_code": contract_mod.PROMPT_REJECTED_NO_WIN}


# ── 版本化档案 ────────────────────────────────────────────────────
class PromptArchive:
    """提示模板版本档案: JSON 落数据目录, 原子写(同 MetaArchive 纪律)。

    每条版本: version/parent_id/guidance/hash/rationale/signals/
    evaluation/action/reason_code/source。active_id 指向生效版;
    回滚不删历史, 而是新建一版复制目标指导并指向它。"""

    def __init__(self, path: str):
        self.path = path

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("versions"), list):
                return data
        except (OSError, ValueError):
            pass
        return {"active_id": "", "versions": []}

    def _save(self, data: dict) -> None:
        from ..core.fsutil import atomic_write_text
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        data = {"active_id": data.get("active_id", ""),
                "versions": data.get("versions", [])[-200:]}
        atomic_write_text(self.path, json.dumps(data, ensure_ascii=False,
                                                indent=1))

    def versions(self) -> list[dict]:
        return list(self._load()["versions"])

    def active(self) -> dict:
        """生效版; 档案为空时返回基线版(空指导, 未落盘也成立)。"""
        data = self._load()
        for entry in data["versions"]:
            if entry.get("id") == data.get("active_id"):
                return entry
        return {"id": "prompt-baseline", "version": 0, "parent_id": "",
                "guidance": "", "hash": guidance_hash(""),
                "action": "baseline",
                "reason_code": contract_mod.PROMPT_NO_CHANGE}

    def active_guidance(self) -> str:
        """生效指导; 档案损坏/指导校验不过 → 空指导(fail closed 到基线)。"""
        guidance = str(self.active().get("guidance") or "")
        return guidance if validate_guidance(guidance)["ok"] else ""

    def _append(self, guidance: str, *, action: str, reason_code: str,
                rationale: list | None = None, signals: dict | None = None,
                evaluation: dict | None = None, source: str = "rules",
                parent_id: str = "", make_active: bool = False) -> dict:
        data = self._load()
        version = max((int(v.get("version") or 0)
                       for v in data["versions"]), default=0) + 1
        entry = {
            "id": f"prompt-v{version}-{uuid.uuid4().hex[:8]}",
            "version": version,
            "parent_id": parent_id or data.get("active_id", ""),
            "guidance": normalize_guidance(guidance),
            "hash": guidance_hash(guidance),
            "created_at": datetime.datetime.now().isoformat(timespec="seconds"),
            "rationale": [str(r)[:300] for r in (rationale or [])],
            "signals": {k: v for k, v in (signals or {}).items()
                        if isinstance(v, (int, float))},
            "evaluation": {k: v for k, v in (evaluation or {}).items()
                           if k != "rows"},
            "action": action, "reason_code": reason_code, "source": source,
        }
        data["versions"].append(entry)
        if make_active:
            data["active_id"] = entry["id"]
        self._save(data)
        return entry

    def previous_guidance(self) -> tuple[str, str]:
        """生效版之前最近一版不同指导 (guidance, entry_id); 无则 ('', '')。"""
        data = self._load()
        active = self.active()
        seen_active = False
        for entry in reversed(data["versions"]):
            if entry.get("id") == active.get("id"):
                seen_active = True
                continue
            if seen_active and entry.get("action") in ("adopt", "rollback",
                                                       "baseline") \
                    and normalize_guidance(entry.get("guidance", "")) != \
                    normalize_guidance(active.get("guidance", "")):
                return entry.get("guidance", ""), entry.get("id", "")
        if normalize_guidance(active.get("guidance", "")):
            return "", "prompt-baseline"   # 基线版(空指导)永远可回滚
        return "", ""

    def rollback(self, reason: str = "手动回滚到上一版提示模板",
                 evaluation: dict | None = None) -> dict:
        """回滚到上一版不同指导(新建版本, 历史保留); 无可回滚版抛错。"""
        guidance, prev_id = self.previous_guidance()
        active = self.active()
        if not prev_id and not guidance:
            raise ValueError("没有可回滚的提示模板版本")
        if normalize_guidance(guidance) == normalize_guidance(
                active.get("guidance", "")):
            raise ValueError("上一版与现版指导相同, 无需回滚")
        return self._append(
            guidance, action="rollback",
            reason_code=contract_mod.PROMPT_ROLLBACK_REGRESSION,
            rationale=[reason], evaluation=evaluation, source="rollback",
            parent_id=prev_id, make_active=True)

    def evolution(self) -> list[dict]:
        """界面演进摘要(不含指导全文, 只给版本/判定/对照数字)。"""
        active_id = self.active().get("id")
        out = []
        for e in self.versions():
            ev = e.get("evaluation") or {}
            out.append({
                "id": e["id"], "version": e.get("version"),
                "created_at": e.get("created_at", ""),
                "action": e.get("action", ""),
                "reason_code": e.get("reason_code", ""),
                "active": e["id"] == active_id,
                "guidance_chars": len(e.get("guidance") or ""),
                "rationale": e.get("rationale") or [],
                "tasks": ev.get("tasks"),
                "current_passed": ev.get("current_passed"),
                "candidate_passed": ev.get("candidate_passed"),
            })
        return out


def archive_path(data_dir: str) -> str:
    return os.path.join(data_dir, "prompt_templates.json")


def active_guidance(data_dir: str) -> str:
    """数据目录的生效指导; 任何异常都回基线(空指导), 不拖垮执行。"""
    try:
        return PromptArchive(archive_path(data_dir)).active_guidance()
    except Exception:
        return ""


def run_prompt_cycle(archive: PromptArchive,
                     candidate_guidance: str | None = None,
                     signals: dict | None = None,
                     model_suggestion: dict | None = None,
                     tasks: list[dict] | None = None,
                     runner=None, source: str = "rules") -> dict:
    """完整闭环: 候选 → 安全校验 → 配对对照 → 判定 → 存档 → 胜出才生效。

    candidate_guidance 给定时用它(手动/模型候选), 否则由信号规则生成。
    tasks/runner 缺一即无对照: 候选只存档不生效。"""
    current = archive.active()
    current_guidance = archive.active_guidance()
    if candidate_guidance is None:
        proposed = propose_candidate(current_guidance, signals or {},
                                     model_suggestion=model_suggestion)
        candidate_text = proposed["guidance"]
        rationale = proposed["rationale"]
        propose_code = proposed["reason_code"]
    else:
        candidate_text = candidate_guidance
        rationale = ["外部提供的候选指导(手动/模型), 仍须过安全扫描与对照"]
        propose_code = contract_mod.PROMPT_CANDIDATE_PROPOSED
    check = validate_guidance(candidate_text)
    if not check["ok"]:
        entry = archive._append(
            "", action="reject", reason_code=check["reason_code"],
            rationale=rationale + check["problems"], signals=signals,
            source=source)   # 不保存被拒原文, 只留问题类别
        return {"current": current, "candidate_guidance": "",
                "validation": check, "evaluation": None,
                "decision": {"action": "keep",
                             "reason_code": check["reason_code"]},
                "archive_entry": entry, "rationale": rationale}
    candidate = check["guidance"]
    if candidate == normalize_guidance(current_guidance):
        entry = archive._append(
            candidate, action="keep",
            reason_code=contract_mod.PROMPT_NO_CHANGE
            if propose_code == contract_mod.PROMPT_NO_CHANGE
            else propose_code,
            rationale=rationale, signals=signals, source=source)
        return {"current": current, "candidate_guidance": candidate,
                "validation": check, "evaluation": None,
                "decision": {"action": "keep",
                             "reason_code": entry["reason_code"]},
                "archive_entry": entry, "rationale": rationale}
    evaluation = None
    if tasks and runner is not None:
        evaluation = paired_prompt_eval(tasks, current_guidance,
                                        candidate, runner)
    decision = decide(evaluation)
    entry = archive._append(
        candidate,
        action="adopt" if decision["action"] == "adopt" else "keep",
        reason_code=decision["reason_code"], rationale=rationale,
        signals=signals, evaluation=evaluation, source=source,
        make_active=decision["action"] == "adopt")
    try:
        from ..core.logsys import log_event
        log_event("prompt", "INFO",
                  f"提示模板判定 {decision['action']} "
                  f"({decision['reason_code']})",
                  code=decision["reason_code"],
                  context={"version": entry["version"]})
    except Exception:
        pass
    return {"current": current, "candidate_guidance": candidate,
            "validation": check, "evaluation": evaluation,
            "decision": decision, "archive_entry": entry,
            "rationale": rationale,
            "effective_guidance": archive.active_guidance()}


def check_regression(archive: PromptArchive, tasks: list[dict],
                     runner) -> dict:
    """生效后复测: 现版 vs 上一版配对对照, 现版回归则自动回滚。

    对照口径与采纳时一致(同一任务集、确定性验收); 样本不足不动。"""
    current_guidance = archive.active_guidance()
    previous, prev_id = archive.previous_guidance()
    if not prev_id and not previous:
        return {"action": "keep", "evaluation": None,
                "reason_code": contract_mod.PROMPT_NO_CHANGE,
                "detail": "没有上一版可对照"}
    evaluation = paired_prompt_eval(tasks or [], previous,
                                    current_guidance, runner)
    if evaluation["verdict"] == "candidate_regresses":
        entry = archive.rollback(
            reason="复测发现现版提示模板回归, 自动回滚到上一版",
            evaluation=evaluation)
        return {"action": "rollback", "evaluation": evaluation,
                "reason_code": contract_mod.PROMPT_ROLLBACK_REGRESSION,
                "archive_entry": entry}
    return {"action": "keep", "evaluation": evaluation,
            "reason_code": contract_mod.PROMPT_REJECTED_NO_WIN
            if evaluation["verdict"] != "insufficient"
            else contract_mod.PROMPT_INSUFFICIENT_EVAL}

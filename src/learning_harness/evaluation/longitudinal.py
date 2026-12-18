# -*- coding: utf-8 -*-
"""longitudinal — 纵向学习曲线工具(M2): 同一任务族多轮重复, 量化
sample efficiency(几轮达到稳定通过)/遗忘率(间隔后复测掉多少)/
负迁移率(有记忆反而失败的比例), 而不是只看单点配对对比。

数据形状(纯函数输入, JSON 可序列化):
  rounds: [{"round": 1, "phase": "candidate"|"baseline"|"retention",
            "runs": [{"task_id", "passed", "prompt_tokens", "latency_ms",
                      "memory_injected_ids"|"memory_injected"}]}]
也接受扁平 runs 列表(每条带 round/phase 字段)。

纪律: 指标只描述观察到的曲线; 没有 baseline 对照时负迁移率报 None
并注明不可测, 不编造。遗忘率需要 retention 轮(间隔/干扰后复测);
没有 retention 轮时同样报 None。样本量与轮数随结果一起报告。
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from .benchmark_runner import PROVIDER_FATAL, PROVIDER_TRANSIENT, _benchmark_confirm
from ..core import errors


def _normalize(rounds) -> list[dict]:
    """统一成 [{round, phase, runs:[...]}] 并按轮次排序。"""
    if not rounds:
        return []
    if isinstance(rounds, dict):  # 记录文件形状 {rounds: [...]} 或 {baseline_round, candidate_rounds, retention_round}
        if "rounds" in rounds:
            rounds = rounds["rounds"]
        else:
            out = []
            if rounds.get("baseline_round"):
                out.append(rounds["baseline_round"])
            out.extend(rounds.get("candidate_rounds") or [])
            if rounds.get("retention_round"):
                out.append(rounds["retention_round"])
            rounds = out
    if rounds and isinstance(rounds[0], dict) and "runs" not in rounds[0]:
        grouped: dict[tuple, list] = {}
        for r in rounds:
            key = (r.get("round", 0), r.get("phase", "candidate"))
            grouped.setdefault(key, []).append(r)
        rounds = [{"round": k[0], "phase": k[1], "runs": v}
                  for k, v in sorted(grouped.items())]
    return sorted(({"round": r.get("round", i), "phase": r.get("phase", "candidate"),
                    "runs": list(r.get("runs") or [])}
                   for i, r in enumerate(rounds)),
                  key=lambda r: (r["round"], r["phase"]))


def _round_stats(runs: list[dict]) -> dict:
    evaluated = [r for r in runs if r.get("passed") is not None]
    passed = sum(1 for r in evaluated if r.get("passed") is True)
    tokens = [r["prompt_tokens"] for r in runs
              if isinstance(r.get("prompt_tokens"), (int, float))]
    lat = [r["latency_ms"] for r in runs
           if isinstance(r.get("latency_ms"), (int, float))]
    injected = []
    for r in runs:
        ids = r.get("memory_injected_ids")
        if ids is None:
            ids = r.get("memory_injected")
        injected.append(len(ids) if isinstance(ids, (list, tuple))
                        else (1 if ids else 0))
    return {
        "n": len(evaluated), "passed": passed,
        "pass_rate": round(passed / len(evaluated), 3) if evaluated else None,
        "avg_prompt_tokens": round(sum(tokens) / len(tokens), 1) if tokens else None,
        "avg_latency_ms": round(sum(lat) / len(lat), 1) if lat else None,
        "avg_injected": round(sum(injected) / len(injected), 2) if injected else None,
        "runs_with_injection": sum(1 for x in injected if x > 0),
    }


def compute_longitudinal(rounds, *, stable_threshold: float = 0.8,
                         stable_window: int = 2) -> dict:
    """纵向指标: 学习曲线 / sample efficiency / 遗忘率 / 负迁移率。

    - sample_efficiency: candidate 轮中首次达到 stable_threshold 且其后
      stable_window 轮(含本轮)都不低于阈值的轮次; 未达到报 None 并给出
      最高轮通过率。另报达到 50% 的轮次(rounds_to_half)作粗粒度参照。
    - forgetting_rate: retention 轮通过率相对 candidate 最后一轮(或峰值轮)
      的下降: absolute(百分点)与 relative(相对下降比例)。无 retention 轮
      报 None。
    - negative_transfer_rate: 与 baseline 同任务配对时, baseline 通过而
      candidate 失败的比例(分母=可配对数); 同时报 positive_transfer_rate。
      无 baseline 轮报 None。配对用 baseline 轮与 candidate 最后一轮,
      以及与全部 candidate 轮的汇总(negative_transfer_all_rounds)。
    """
    norm = _normalize(rounds)
    curve = [{"round": r["round"], "phase": r["phase"], **_round_stats(r["runs"])}
             for r in norm]
    cand = [c for c in curve if c["phase"] == "candidate" and c["pass_rate"] is not None]
    base = [c for c in curve if c["phase"] == "baseline"]
    retention = [c for c in curve if c["phase"] == "retention"]

    # sample efficiency
    rounds_to_stable = None
    for i, c in enumerate(cand):
        window = cand[i:i + stable_window]
        if len(window) >= stable_window and all(
                w["pass_rate"] >= stable_threshold for w in window):
            rounds_to_stable = c["round"]
            break
    if rounds_to_stable is None and cand and len(cand) < stable_window \
            and cand[-1]["pass_rate"] >= stable_threshold:
        rounds_to_stable = cand[-1]["round"]  # 轮数不足窗口时以末轮为准并注明
    rounds_to_half = next((c["round"] for c in cand if c["pass_rate"] >= 0.5), None)
    peak = max((c["pass_rate"] for c in cand), default=None)
    auc = (round(sum(c["pass_rate"] for c in cand) / len(cand), 3)
           if cand else None)

    # 遗忘率
    forgetting = None
    if retention and cand:
        ref_last = cand[-1]["pass_rate"]
        ref_peak = peak
        ret = retention[-1]["pass_rate"]
        if ret is not None:
            forgetting = {
                "retention_pass_rate": ret,
                "reference_last_candidate": ref_last,
                "reference_peak_candidate": ref_peak,
                "absolute_drop_vs_last": round(ref_last - ret, 3),
                "absolute_drop_vs_peak": round(ref_peak - ret, 3),
                "relative_drop_vs_peak": (round((ref_peak - ret) / ref_peak, 3)
                                          if ref_peak else None),
                "note": "retention 轮为间隔/干扰后复测; 间隔长度见记录的协议说明, "
                        "短间隔探针不等于长期遗忘",
            }

    # 负迁移 / 正迁移(与 baseline 同任务配对)
    def _transfer(cand_runs: list[dict]) -> dict | None:
        if not base:
            return None
        base_runs = next(r["runs"] for r in norm if r["phase"] == "baseline")
        base_by_task: dict[str, list] = {}
        for r in base_runs:
            if r.get("passed") is not None:
                base_by_task.setdefault(r.get("task_id"), []).append(bool(r["passed"]))
        paired = neg = pos = 0
        for r in cand_runs:
            if r.get("passed") is None or r.get("task_id") not in base_by_task:
                continue
            base_passed = any(base_by_task[r["task_id"]])
            paired += 1
            if base_passed and not r["passed"]:
                neg += 1
            elif not base_passed and r["passed"]:
                pos += 1
        if not paired:
            return None
        return {"paired": paired, "negative": neg, "positive": pos,
                "negative_transfer_rate": round(neg / paired, 3),
                "positive_transfer_rate": round(pos / paired, 3)}

    cand_rounds_runs = [r["runs"] for r in norm if r["phase"] == "candidate"]
    transfer_last = _transfer(cand_rounds_runs[-1]) if cand_rounds_runs else None
    transfer_all = _transfer([run for runs in cand_rounds_runs for run in runs]) \
        if cand_rounds_runs else None

    notes = []
    if not base:
        notes.append("无 baseline 轮: 负迁移率不可测")
    if not retention:
        notes.append("无 retention 轮: 遗忘率不可测")
    if rounds_to_stable is None and cand:
        notes.append(f"candidate 轮未达到稳定阈值 {stable_threshold:.0%}"
                     f"(峰值 {peak:.0%}), sample efficiency 记为未达到")
    return {
        "curve": curve,
        "candidate_rounds": len(cand),
        "sample_efficiency": {
            "stable_threshold": stable_threshold,
            "stable_window": stable_window,
            "rounds_to_stable": rounds_to_stable,
            "rounds_to_half": rounds_to_half,
            "peak_pass_rate": peak,
            "mean_pass_rate_auc": auc,
            "first_candidate_pass_rate": cand[0]["pass_rate"] if cand else None,
            "last_candidate_pass_rate": cand[-1]["pass_rate"] if cand else None,
            "baseline_pass_rate": base[0]["pass_rate"] if base else None,
        },
        "forgetting": forgetting,
        "negative_transfer_last_round": transfer_last,
        "negative_transfer_all_rounds": transfer_all,
        "notes": notes,
        "disclaimer": "纵向描述指标: 轮次间记忆状态会变化(学习开启时), "
                      "曲线不构成与单点配对实验同等强度的因果证据; "
                      "结论边界见 docs/learning-report-card.md",
    }


async def run_longitudinal(harness, dataset, *, rounds: int = 4, base_dir: str,
                           gap_s: float = 0.0, max_retries: int = 3,
                           backoff_s: float = 20.0, log=print, sleep=None,
                           seed_dataset=None, distractor_dataset=None,
                           retention: bool = True) -> dict:
    """跑一轮纵向学习曲线: [seed] → baseline 轮(无记忆) → candidate
    多轮(有记忆+学习开启, 记忆随轮次演化) → [干扰任务] → retention 轮
    (有记忆, 学习关闭)。

    与配对 benchmark 的区别: 这里记忆不冻结——测的正是"随经验积累
    是否越做越好"。provider 瞬时错误重试、致命错误中止的纪律与
    benchmark_runner 一致; 中止时已跑部分存为无效记录。
    """
    from .benchmark_runner import _seed_workspace
    sleep = sleep or asyncio.sleep
    os.makedirs(os.path.join(base_dir, "results"), exist_ok=True)
    retried = 0
    record: dict = {"label": "longitudinal", "rounds_planned": rounds,
                    "tasks": [t["task_id"] for t in dataset.tasks],
                    "started_note": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "seed_runs": [], "rounds": [], "distractor_runs": []}

    async def execute(task, *, use_memory, learn, phase, round_no, repeat=0):
        nonlocal retried
        attempt = 0
        while True:
            suffix = "" if attempt == 0 else f"-retry{attempt}"
            ws_dir = os.path.join(
                base_dir, f"{phase}-r{round_no}-{task['task_id']}-{repeat}{suffix}")
            _seed_workspace(ws_dir, task.get("seed_files") or {})
            try:
                out = await harness.execute(
                    task["goal"], task["acceptance"], task.get("task_type"),
                    use_memory=use_memory, learn=learn, workspace=ws_dir,
                    confirm_fn=_benchmark_confirm, freeze_memory=False)
            except errors.HarnessError as e:
                if e.code in PROVIDER_FATAL:
                    raise _LongitudinalAborted(
                        f"模型服务错误, 纵向实验中止: {e.code}: {e.message_safe}") from e
                raise
            code = out.get("error_code", "")
            if code in PROVIDER_FATAL:
                raise _LongitudinalAborted(
                    f"模型服务错误, 纵向实验中止: {code}: {out.get('reply', '')[:160]}")
            if code in PROVIDER_TRANSIENT and attempt < max_retries:
                retried += 1
                wait = backoff_s * 2 ** attempt
                log(f"    ! 模型服务瞬时错误({code}), {wait:.0f}s 后重跑"
                    f"({attempt + 1}/{max_retries})")
                await sleep(wait)
                attempt += 1
                continue
            break
        usage = out.get("usage_total") or {}
        reflection = out.get("reflection") or {}
        run = {"task_id": task["task_id"], "passed": out["passed"],
               "latency_ms": out["latency_ms"], "task_type": task.get("task_type"),
               "memory_injected_ids": list(out.get("memory_injected") or []),
               "prompt_tokens": usage.get("prompt_tokens"),
               "completion_tokens": usage.get("completion_tokens"),
               "model_calls": out.get("model_calls"),
               "tool_calls": out.get("tool_calls"), "turns": out.get("turns"),
               "error_code": code, "retried": attempt > 0,
               "contract_actions": out.get("contract_actions") or [],
               "proposals": [{"status": p.get("status"), "title": p.get("title"),
                              "reason_codes": p.get("reason_codes")}
                             for p in reflection.get("proposals") or []]}
        log(f"  [{phase} r{round_no}] {task['task_id']:<24} "
            f"{'通过' if out['passed'] else '未通过'} · "
            f"{out['latency_ms'] / 1000:.1f}s · 注入 {len(run['memory_injected_ids'])} 条"
            + (f" · {code}" if code else ""))
        if gap_s:
            await sleep(gap_s)
        return run

    async def run_round(tasks, *, use_memory, learn, phase, round_no):
        runs = []
        for task in tasks:
            runs.append(await execute(task, use_memory=use_memory, learn=learn,
                                      phase=phase, round_no=round_no))
        entry = {"round": round_no, "phase": phase, "runs": runs}
        record["rounds"].append(entry)
        return entry

    path = os.path.join(base_dir, "results",
                        f"longitudinal-{time.strftime('%Y%m%d-%H%M%S')}.json")
    try:
        if seed_dataset is not None:
            for task in seed_dataset.tasks:
                record["seed_runs"].append(await execute(
                    task, use_memory=True, learn=True, phase="seed", round_no=0))
        await run_round(dataset.tasks, use_memory=False, learn=False,
                        phase="baseline", round_no=0)
        for r in range(1, rounds + 1):
            await run_round(dataset.tasks, use_memory=True, learn=True,
                            phase="candidate", round_no=r)
        if distractor_dataset is not None:
            for task in distractor_dataset.tasks:
                record["distractor_runs"].append(await execute(
                    task, use_memory=True, learn=False,
                    phase="distractor", round_no=rounds))
        if retention:
            await run_round(dataset.tasks, use_memory=True, learn=False,
                            phase="retention", round_no=rounds + 1)
    except _LongitudinalAborted as e:
        record["valid"] = False
        record["abort_reason"] = e.message_safe
        record["provider_errors"] = {"retried_then_ok": retried, "unresolved": 1}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False, indent=1, default=str)
        record["path"] = path
        raise _LongitudinalAborted(f"{e.message_safe} (已跑完的部分已存为无效记录: {path})") from e

    unresolved = sum(1 for entry in record["rounds"] for r in entry["runs"]
                     if r.get("error_code") in PROVIDER_TRANSIENT)
    record["valid"] = unresolved == 0
    record["provider_errors"] = {"retried_then_ok": retried, "unresolved": unresolved}
    record["metrics"] = compute_longitudinal(record["rounds"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=1, default=str)
    record["path"] = path
    return record


class _LongitudinalAborted(errors.HarnessError):
    code = "LONGITUDINAL_ABORTED"
    retryable = False


# 对外别名(与 benchmark_runner.BenchmarkAborted 对齐)
LongitudinalAborted = _LongitudinalAborted

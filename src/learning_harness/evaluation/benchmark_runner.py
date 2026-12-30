# -*- coding: utf-8 -*-
"""benchmark_runner — 基准实验的执行策略(EVA-005)。

模型服务侧的错误(额度耗尽 / 限速 / 网络 / 空响应)不是 Agent 的表现:
- 瞬时错误 → 指数退避后重跑该次运行;
- 致命错误(额度、鉴权) → 中止整个实验, 已跑完的部分标为"无效"保留;
- 重试后仍未恢复 → 这次运行记下来, 整个实验标为无效。
绝不能把它们混进"任务失败"里污染结论。
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import time

from ..core import errors
from .experiments import ExperimentRunner

PROVIDER_FATAL = frozenset({"MODEL_QUOTA_EXHAUSTED", "MODEL_AUTH_ERROR"})          # 重试没有意义
PROVIDER_TRANSIENT = frozenset({"MODEL_RATE_LIMIT", "MODEL_UNAVAILABLE", "MODEL_TIMEOUT",
                                "MODEL_BAD_RESPONSE", "MODEL_EMPTY_RESPONSE"})
# 通常是限速 / 空响应; EMPTY_RESPONSE 曾漏在集外, 空回答被记成任务失败
# 污染配对结论(第81轮 Groq 批次实证, 该批作废不计分)


def _benchmark_confirm(kind: str, message: str) -> bool:
    """基准工作区是一次性隔离目录: 批准其中的 workspace 文件工具(覆盖种子文件
    是 edit 类任务的正常路径, 非交互下无人审批会让整类任务假失败);
    shell 等其余工具一律不批, 保持最高风险闸门。ask_user 同样不答。"""
    if kind != "approval":
        return False
    tool = message.split(":", 1)[0].strip()
    return tool.startswith("workspace.")


class BenchmarkAborted(errors.HarnessError):
    code = "BENCHMARK_ABORTED"
    retryable = False


async def run_experiment(harness, dataset, runs_per_task: int, base_dir: str, gap_s: float = 0.0,
                         max_retries: int = 3, backoff_s: float = 20.0, log=print, sleep=None) -> dict:
    """跑一次 有/无记忆 配对实验。返回 ExperimentRunner 的结果, 另附:
    valid(是否有未恢复的服务侧错误) 与 provider_errors(重试统计)。"""
    sleep = sleep or asyncio.sleep
    retried = 0
    sink: dict = {}

    async def execute(goal, acceptance, use_memory, task_id, repeat):
        nonlocal retried
        task = next((t for t in dataset.tasks if t["task_id"] == task_id), {})
        task_type = task.get("task_type")
        phase = "mem" if use_memory else "base"
        attempt = 0
        while True:
            suffix = "" if attempt == 0 else f"-retry{attempt}"      # 重跑用新的工作区, 不留上一次的半成品
            ws_dir = os.path.join(base_dir, f"{task_id}-{phase}-{repeat}{suffix}")
            _seed_workspace(ws_dir, task.get("seed_files") or {})
            try:
                out = await harness.execute(goal, acceptance, task_type, use_memory=use_memory, learn=False,
                                             workspace=ws_dir, confirm_fn=_benchmark_confirm,
                                             freeze_memory=True)  # 配对阶段记忆不中途变化(预注册协议)
            except errors.HarnessError as e:                          # 运行还没开始就失败(如缺密钥)
                if e.code in PROVIDER_FATAL:
                    raise BenchmarkAborted(f"模型服务错误, 实验中止: {e.code}: {e.message_safe}") from e
                raise
            code = out.get("error_code", "")
            if code in PROVIDER_FATAL:
                raise BenchmarkAborted(f"模型服务错误, 实验中止: {code}: {out.get('reply', '')[:160]}")
            if code in PROVIDER_TRANSIENT and attempt < max_retries:
                retried += 1
                wait = backoff_s * 2 ** attempt
                log(f"    ! 模型服务瞬时错误({code}), {wait:.0f}s 后重跑({attempt + 1}/{max_retries})")
                await sleep(wait)
                attempt += 1
                continue
            break
        verdict = "通过" if out["passed"] else "未通过"
        log(f"  {task_id:<22} {'有记忆' if use_memory else '无记忆'} #{repeat + 1}: {verdict} · "
            f"{out['latency_ms'] / 1000:.1f}s · 注入 {len(out['memory_injected'])} 条"
            + (f" · {code}" if code else "") + ("  (重跑后)" if attempt else ""))
        if gap_s:
            await sleep(gap_s)
        usage = out.get("usage_total") or {}
        return {"passed": out["passed"], "latency_ms": out["latency_ms"],
                "task_type": task_type,  # 纵向报告按 task_type 分组, 此前缺失全归 unknown
                "memory_injected": bool(out["memory_injected"]),
                "memory_injected_ids": list(out["memory_injected"]),
                # token 成本是发布清单要求记录的量, 此前 runner 直接丢弃
                "prompt_tokens": usage.get("prompt_tokens"),
                "completion_tokens": usage.get("completion_tokens"),
                "model_calls": out.get("model_calls"),
                "tool_calls": out.get("tool_calls"),
                "turns": out.get("turns"),
                "error_code": code, "retried": attempt > 0}

    runner = ExperimentRunner(dataset, os.path.join(base_dir, "results"))
    try:
        result = await runner.run_paired(execute, runs_per_task=runs_per_task, label="memory", sink=sink)
    except BenchmarkAborted as e:
        partial = {"label": "memory", "aborted": True, "valid": False, "abort_reason": e.message_safe,
                   "started_note": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "baseline_runs": sink.get("baseline", []), "candidate_runs": sink.get("candidate", [])}
        path = os.path.join(runner.results_dir, f"experiment-{_stamp()}-memory-ABORTED.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(partial, f, ensure_ascii=False, indent=1, default=str)
        raise BenchmarkAborted(f"{e.message_safe} (已跑完的部分已存为无效实验: {path})") from e

    unresolved = sum(1 for r in result["baseline_runs"] + result["candidate_runs"]
                     if r.get("error_code") in PROVIDER_TRANSIENT)
    result["valid"] = unresolved == 0
    # 合同处置: 判定退化/初步有效时对参与记忆自动回滚/退役/晋级; 无效实验不处置。
    injected_ids = sorted({mid for r in result["candidate_runs"]
                           for mid in r.get("memory_injected_ids", [])})
    result["contract_disposition"] = (
        harness.governance.apply_benchmark_disposition(
            injected_ids, result["report"],
            experiment_id=os.path.basename(result["path"]))
        if result["valid"] and hasattr(harness, "governance") else [])
    result["provider_errors"] = {"retried_then_ok": retried, "unresolved": unresolved}
    with open(result["path"], "w", encoding="utf-8") as f:             # 把有效性标记写回结果文件
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)
    return result


def _stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _seed_workspace(ws_dir: str, seed_files: dict) -> None:
    """把 benchmark 任务的种子文件写入该次运行的独立工作区(路径必须留在工作区内)。"""
    from ..tools.workspace import resolve_in_workspace
    os.makedirs(ws_dir, exist_ok=True)
    for rel, content in seed_files.items():
        target = resolve_in_workspace(ws_dir, str(rel))
        target.parent.mkdir(parents=True, exist_ok=True)
        # newline="\n": 种子内容逐字节一致, Windows 上不被翻译成 CRLF
        target.write_text(str(content), encoding="utf-8", newline="\n")

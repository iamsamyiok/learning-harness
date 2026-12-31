# -*- coding: utf-8 -*-
"""task_ledger — 真实任务成功率台账(2026-12-31 用户定加强项2)。

派活从感觉变数据: 每条 ctl 任务到终态记一行 JSONL
(data_dir/task-ledger.jsonl, append-only, 按 task_id 幂等去重):
任务类型/复杂度/渠道/成败(outcome)/返工信号/耗时/轮数/工具数。
不存 goal 原文(只存类型与复杂度, 防敏感内容落台账)。

统计 summarize(): 按类型/渠道/复杂度档给 n、成功率(verified_success)、
返工率(验收未过或换渠道后才成)、耗时中位, 并给人话结论
「哪类活派 lh 划算」(n>=5 且成功率>=80% 划算; <50% 不划算;
样本不足明说不下结论, 不编造)。
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime, timezone
from pathlib import Path

_TYPES = (
    ("coding", ("代码", "编程", "函数", "脚本", "bug", "重构", ".py",
                ".js", "测试", "实现", "程序", "cli", "api")),
    ("research", ("调研", "研究", "查", "搜索", "核实", "对比", "报告",
                  "新闻", "收集", "清单")),
    ("writing", ("写", "文章", "纪要", "周报", "邮件", "文案", "总结",
                 "翻译")),
    ("data", ("csv", "数据", "金额", "表格", "统计", "导出", "导入",
              "数据库", "sql")),
    ("file_ops", ("文件", "整理", "移动", "重命名", "备份", "目录")),
)


def classify_task(goal: str) -> str:
    g = (goal or "").lower()
    best, hits = "other", 0
    for name, words in _TYPES:
        n = sum(1 for w in words if w in g)
        if n > hits:
            best, hits = name, n
    return best


def complexity_band(score: float) -> str:
    return ("simple" if score < 1.0 else
            "medium" if score < 2.0 else "complex")


def ledger_path(data_dir) -> Path:
    return Path(data_dir) / "task-ledger.jsonl"


def _channel_of(result: dict) -> str:
    for k in ("channel", "provider_id", "provider", "model_channel"):
        if result.get(k):
            return str(result[k])
    pe = result.get("provider_errors") or {}
    if isinstance(pe, dict) and pe.get("final_channel"):
        return str(pe["final_channel"])
    return ""


def record_terminal(data_dir, task: dict, result: dict | None,
                    events: list | None = None) -> bool:
    """终态记一行; 同 task_id 已记过返回 False(幂等, 对账/重复 finish 不双计)。"""
    result = result or {}
    tid = str(task.get("id") or "")
    if not tid:
        return False
    p = ledger_path(data_dir)
    try:
        if p.exists() and tid in p.read_text(encoding="utf-8"):
            # 粗筛后逐行确认, 防 id 子串误判
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    if json.loads(line).get("task_id") == tid:
                        return False
                except ValueError:
                    continue
    except OSError:
        pass
    from .adaptive_budget import complexity_score
    score, _ = complexity_score(str(task.get("goal") or ""))
    outcome = str(result.get("outcome") or "")
    status = str(task.get("status") or result.get("status") or "")
    checks = result.get("checks") or []
    failed_checks = sum(1 for c in checks
                        if isinstance(c, dict) and c.get("passed") is False)
    pe = result.get("provider_errors") or {}
    failovers = int(pe.get("failovers") or 0) if isinstance(pe, dict) else 0
    timing = result.get("timing_ms") or {}
    duration_s = (round(float(timing.get("total_ms") or 0) / 1000, 1)
                  if timing.get("total_ms") else
                  round(float(result.get("latency_ms") or 0) / 1000, 1))
    row = {
        "task_id": tid,
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "type": classify_task(str(task.get("goal") or "")),
        "complexity": score, "band": complexity_band(score),
        "channel": _channel_of(result),
        "status": status, "outcome": outcome,
        "success": outcome == "verified_success",
        # 返工信号: 验收未过 / 有失败检查 / 换过渠道才完成
        "rework": bool(failed_checks or failovers
                       or outcome in ("unverified", "failed")),
        "failovers": failovers, "failed_checks": failed_checks,
        "duration_s": duration_s,
        "turns": int(result.get("turns") or 0),
        "tool_calls": int(result.get("tool_calls") or 0),
        "model_calls": int(result.get("model_calls") or 0),
        "error_code": str(task.get("error_code")
                          or result.get("error_code") or ""),
    }
    # 端到端漏斗(Quick 项2): 每环节进入/失败/类别, 从事件流分类
    try:
        from .funnel import funnel_from_events
        row["funnel"] = funnel_from_events(events or [], result)
    except Exception:
        row["funnel"] = {}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def read_rows(data_dir) -> list[dict]:
    p = ledger_path(data_dir)
    rows = []
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and r.get("task_id"):
                rows.append(r)
    except OSError:
        pass
    return rows


def _stats(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0, "success_rate": None, "rework_rate": None,
                "median_duration_s": None}
    durs = [r["duration_s"] for r in rows if r.get("duration_s")]
    return {
        "n": n,
        "success_rate": round(sum(1 for r in rows if r.get("success")) / n, 3),
        "rework_rate": round(sum(1 for r in rows if r.get("rework")) / n, 3),
        "median_duration_s": (round(statistics.median(durs), 1)
                              if durs else None),
    }


def summarize(data_dir) -> dict:
    rows = read_rows(data_dir)
    by = {}
    for key in ("type", "channel", "band"):
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(str(r.get(key) or "unknown"), []).append(r)
        by[key] = {k: _stats(v) for k, v in sorted(groups.items())}
    verdicts = []
    for t, s in by["type"].items():
        if s["n"] < 5:
            verdicts.append(f"{t}: 样本 {s['n']} 不足 5, 不下结论")
        elif s["success_rate"] >= 0.8:
            verdicts.append(f"{t}: 成功率 {s['success_rate']:.0%} "
                            f"(n={s['n']}), 派 lh 划算")
        elif s["success_rate"] < 0.5:
            verdicts.append(f"{t}: 成功率 {s['success_rate']:.0%} "
                            f"(n={s['n']}), 不划算, 慎派")
        else:
            verdicts.append(f"{t}: 成功率 {s['success_rate']:.0%} "
                            f"(n={s['n']}), 可派但要验收把关")
    from .funnel import summarize_funnel
    from .redteam import reverify_stats
    return {"total": _stats(rows), "by_type": by["type"],
            "by_channel": by["channel"], "by_band": by["band"],
            "verdicts": verdicts,
            "funnel": summarize_funnel(rows),
            "reverify": reverify_stats(rows)}

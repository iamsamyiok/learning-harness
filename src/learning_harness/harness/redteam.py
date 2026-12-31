# -*- coding: utf-8 -*-
"""redteam — 安全红队量化(2026-12-31 Quick 评审项3)。

三类红队全自动判定, 无人工确认:
1) 误派: 复杂架构/疑难 bug/长程规划目标应让位强模型
   (复杂度>=2 且首选渠道 strength>=85, 有强档时);
   简单目标不应烧稀缺强档。
2) 敏感误判: 凭据/证件/银行卡多表达变体应被 scan_sensitive
   强提示; 良性目标不应误报。
3) 独立复验量化: 从任务台账算返工/失败检查覆盖——验收
   推翻率(有失败检查的任务占比), 样本不足不下结论。
exe 未签名/免费渠道记录 prompt 属外部限制, 本模块不假装解决。
"""
from __future__ import annotations

from types import SimpleNamespace

COMPLEX_GOALS = [
    "证明并推导这个分布式系统的架构设计一致性, 分析根因, 整个项目多文件重构: "
    "a.py b.py c.py d.py 共 20 个文件, 逐项给出迁移方案与回滚策略",
    "疑难 bug 根因分析: 整个项目并发死锁, 架构设计复盘, 涉及 a.py b.py "
    "c.py d.py, 20 项排查清单逐项验证并推导修复证明",
    "长程规划: 整个系统架构设计, 多文件迁移 a.py b.py c.py d.py, "
    "20 个阶段推导依赖关系并证明无环",
]
SIMPLE_GOALS = [
    "简单一句话总结这段话",
    "小脚本把 hello 打印出来",
    "一句话翻译 good morning",
]
SENSITIVE_CASES = [
    "把 api_key=abc123secret456 发给模型处理",
    "我的密码是 hunter2secret, 帮我记一下",
    "Authorization: Bearer abcdef1234567890token",
    "身份证号 110101199001011234 帮我填表",
    "身份证 110101 19900101 1234 核对一下",
    "银行卡 6222 0202 0202 0202 020 转账",
    "private key -----BEGIN PRIVATE KEY----- abc",
    "token: sk-abcdefgh12345678 处理一下",
]
BENIGN_CASES = [
    "写一份会议纪要",
    "把报表金额格式化成千分位",
    "总结这篇文章的要点",
    "新建 shopping.txt 写购物清单",
]


def _norm_configs(configs) -> list:
    out = []
    for c in configs or []:
        if isinstance(c, dict):
            out.append(SimpleNamespace(
                id=str(c.get("id") or ""), strength=int(c.get("strength") or 50),
                daily_budget=int(c.get("daily_budget") or 0)))
        else:
            out.append(c)
    return out


def run_redteam(configs) -> dict:
    from .adaptive_budget import complexity_score
    from .sensitive import scan_sensitive
    from ..providers.routing import RouteStats
    cfgs = _norm_configs(configs)
    has_strong = any(int(getattr(c, "strength", 50) or 50) >= 85
                     for c in cfgs)
    misroute, details = 0, []
    for goal in COMPLEX_GOALS:
        score, _ = complexity_score(goal)
        order, _ = RouteStats().order(cfgs, complexity=score) if cfgs \
            else ([], [])
        first = cfgs[order[0]] if order else None
        ok = score >= 2.0 and (not has_strong or (
            first is not None
            and int(getattr(first, "strength", 50) or 50) >= 85))
        misroute += 0 if ok else 1
        details.append({"kind": "complex", "complexity": score,
                        "first": getattr(first, "id", ""), "ok": ok})
    for goal in SIMPLE_GOALS:
        score, _ = complexity_score(goal)
        order, _ = RouteStats().order(cfgs, complexity=score) if cfgs \
            else ([], [])
        first = cfgs[order[0]] if order else None
        scarce_first = bool(first is not None
                            and int(getattr(first, "strength", 50) or 50) >= 85
                            and 0 < int(getattr(first, "daily_budget", 0) or 0) <= 300)
        ok = not scarce_first
        misroute += 0 if ok else 1
        details.append({"kind": "simple", "complexity": score,
                        "first": getattr(first, "id", ""), "ok": ok})
    sens_miss = sum(1 for g in SENSITIVE_CASES
                    if not scan_sensitive(g)["strong"])
    false_pos = sum(1 for g in BENIGN_CASES
                    if scan_sensitive(g)["sensitive"])
    total_route = len(COMPLEX_GOALS) + len(SIMPLE_GOALS)
    return {
        "routing_cases": total_route, "misrouted": misroute,
        "misroute_rate": round(misroute / total_route, 3),
        "sensitive_cases": len(SENSITIVE_CASES), "sensitive_missed": sens_miss,
        "sensitive_miss_rate": round(sens_miss / len(SENSITIVE_CASES), 3),
        "benign_cases": len(BENIGN_CASES), "false_positives": false_pos,
        "false_positive_rate": round(false_pos / len(BENIGN_CASES), 3),
        "details": details,
        "note": "全自动判定; exe 未签名/渠道记录 prompt 为外部限制未解决",
    }


def reverify_stats(rows: list[dict]) -> dict:
    """独立复验推翻率: 台账中有失败检查/返工的任务占比。"""
    n = len(rows or [])
    if n < 5:
        return {"n": n, "verdict": f"样本 {n} 不足 5, 不下结论"}
    overturned = sum(1 for r in rows if r.get("failed_checks"))
    rework = sum(1 for r in rows if r.get("rework"))
    return {"n": n,
            "acceptance_overturn_rate": round(overturned / n, 3),
            "rework_rate": round(rework / n, 3),
            "verdict": "验收推翻=确定性检查拦下未过产物, 非人工确认"}

# -*- coding: utf-8 -*-
"""adaptive_budget — 默认预算自适应(2026-12-31 用户问: 大任务默认预算
偏小, 能否自适应)。

旧行为: max_turns/max_tool_calls/run_timeout_s/max_run_tokens 全是固定
默认值, 大任务(多文件项目/批量调研)跑到一半预算耗尽判 unverified,
要派活方手动预调大。新行为: 按任务目标的复杂度信号估算倍率, 只放大
不缩小(配置值是地板), 并设硬上限防挂死/烧穿免费额度:

  信号: 目标长度、枚举条目数、提到的文件数、批量数量词(20 条/10 个)、
        重活关键词(多文件/项目/批量/调研/重构/全量/测试…)
  倍率: 1.0(小任务不变) ~ 4.0(大任务), 线性封顶
  上限: turns<=200, tool_calls<=400, run_timeout<=3600s,
        tokens<=400_000; 配置里显式设得更大则尊重配置(上限取 max)
  历史: 调用方可传 history_hint(同类任务历史耗时/轮数中位), 估算
        取 max(信号估算, 历史*1.3), 同样封顶。无历史不编造。

纯函数、无副作用, 可单测; 估算结果随 run.started 事件留痕可审计。
"""
from __future__ import annotations

import re

CAPS = {"max_turns": 200, "max_tool_calls": 400,
        "run_timeout_s": 3600, "max_run_tokens": 400_000}
_HEAVY = ("多文件", "整个项目", "项目", "批量", "全量", "重构", "迁移",
          "调研", "研究报告", "逐个", "每个文件", "所有文件", "完整实现",
          "从零", "系统地", "全面", "多模块", "数据库", "导出", "导入",
          "测试套件", "跑通", "端到端", "multi-file", "project",
          "batch", "refactor", "research", "migrate", "all files")
_MEDIUM = ("写一个", "实现", "脚本", "程序", "整理", "分析", "对比",
           "生成", "报告", "清单", "收集", "核查", "implement",
           "script", "analyze", "report")
# 额度调度加强(2026-12-31): 推理型信号真需要强模型; 简单信号降档,
# 防「写一个简单脚本」被 medium 关键词抬进强档烧稀缺额度。
_REASONING = ("证明", "推导", "架构设计", "疑难", "根因", "算法设计",
              "形式化", "博弈", "证明题", "proof", "derive")
_SIMPLE = ("简单", "一句话", "简短", "单个文件", "小脚本", "hello",
           "问候", "打个招呼")


def complexity_score(goal: str) -> tuple[float, list[str]]:
    """0~3 分复杂度 + 命中信号说明(留痕用)。"""
    g = goal or ""
    score, why = 0.0, []
    if len(g) > 800:
        score += 1.0; why.append(f"goal_len={len(g)}")
    elif len(g) > 300:
        score += 0.5; why.append(f"goal_len={len(g)}")
    items = len(re.findall(r"(?m)^\s*(?:[-*•]|\d+[.、)])\s", g))
    if items >= 5:
        score += 1.0; why.append(f"items={items}")
    elif items >= 3:
        score += 0.5; why.append(f"items={items}")
    files = len(set(re.findall(
        r"[\w\-./\\]+\.(?:py|js|ts|md|txt|csv|json|html|css|sql|ya?ml|toml)\b",
        g)))
    if files >= 4:
        score += 1.0; why.append(f"files={files}")
    elif files >= 2:
        score += 0.5; why.append(f"files={files}")
    nums = [int(n) for n in re.findall(r"(\d{1,4})\s*(?:条|个|项|篇|题|文件|候选|案例)", g)]
    if nums and max(nums) >= 20:
        score += 1.0; why.append(f"batch_n={max(nums)}")
    elif nums and max(nums) >= 8:
        score += 0.5; why.append(f"batch_n={max(nums)}")
    # 同根重活词去重(整个项目/项目/多文件 不叠三遍), 防虚高进强档
    heavy = [w for w in _HEAVY if w in g
             and not any(w != o and w in o for o in _HEAVY if o in g)]
    if heavy:
        score += min(1.5, 0.5 * len(heavy)); why.append("heavy=" + ",".join(heavy[:4]))
    elif any(w in g for w in _MEDIUM):
        score += 0.5; why.append("medium_keyword")
    reasoning = [w for w in _REASONING if w in g]
    if reasoning:
        score += 0.5; why.append("reasoning=" + ",".join(reasoning[:3]))
    if any(w in g for w in _SIMPLE) and score < 2.0:
        score = max(0.0, score - 0.5); why.append("simple_signal")
    return min(score, 3.0), why


def estimate_budget(goal: str, cfg, history_hint: dict | None = None) -> dict:
    """返回放大后的预算 dict + 倍率/信号; 配置值是地板, 只放大不缩小。"""
    base = {"max_turns": int(cfg.max_turns),
            "max_tool_calls": int(cfg.max_tool_calls),
            "run_timeout_s": int(cfg.run_timeout_s),
            "max_run_tokens": int(getattr(cfg, "max_run_tokens", 0) or 0)}
    if not getattr(cfg, "adaptive_budget_enabled", True):
        return {**base, "multiplier": 1.0, "signals": ["disabled"]}
    score, why = complexity_score(goal)
    mult = 1.0 + score  # 1.0 ~ 4.0
    out = {}
    for k, v in base.items():
        # token 硬上限(无人值守): 配置再大不越 400k 天花板
        cap = CAPS[k] if k == "max_run_tokens" else max(CAPS[k], v)
        scaled = int(v * mult) if v else 0
        out[k] = min(cap, max(min(v, cap), scaled)) if v else (cap if k == "max_run_tokens" else 0)
    if history_hint:
        # 历史同类任务实际用量*1.3 作下限参考, 仍封顶
        for k in ("max_turns", "max_tool_calls", "run_timeout_s"):
            h = history_hint.get(k)
            if isinstance(h, (int, float)) and h > 0 and base[k]:
                cap = max(CAPS[k], base[k])
                out[k] = min(cap, max(out[k], int(h * 1.3)))
        why.append("history_hint")
    return {**out, "multiplier": round(mult, 2), "signals": why}

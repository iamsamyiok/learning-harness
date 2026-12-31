# -*- coding: utf-8 -*-
"""generalization — 学习证据补强(2026-12-31 Quick 评审项1)。

两件确定性机制(全自动判定, 无人工确认队列):
1) 通用推理对照任务集: 与十二惯例任务族不重叠、非惯例/流程类
   (逻辑/数列/集合/排序/概率), 每题确定性判分; 配对报告学前/学后
   正确率, 天花板(学前全对)明说测不出, 样本不足不下结论——
   不把惯例迁移冒充通用推理提升。
2) 教错退出扩大样本: 多领域错惯例批量入试用, 模拟回归触发
   合同自动回滚, 统计回滚率与退出轮次分布。这是机制层样本
   (判定走真实 lifecycle), 不是真实模型照做样本, 报告明标。
长期保留 4/9/15/23 天检查点已排定时, 本模块不伪造时间。
"""
from __future__ import annotations

import re
import statistics

# 每题: id/领域/题面/确定性判分(答案文本须含的规范化 token)
TASKS = [
    {"id": "gen-logic-1", "domain": "logic",
     "goal": "所有 A 都是 B, 有些 B 是 C。能否推出有些 A 是 C? 只答能或不能并一句话理由。",
     "accept": ["不能"]},
    {"id": "gen-logic-2", "domain": "logic",
     "goal": "若下雨则地湿, 地没湿。能否推出没下雨? 只答能或不能。",
     "accept": ["能"]},
    {"id": "gen-seq-1", "domain": "sequence",
     "goal": "数列 2,6,12,20,30 下一项是多少? 只答数字。",
     "accept": ["42"]},
    {"id": "gen-seq-2", "domain": "sequence",
     "goal": "数列 1,1,2,3,5,8 下一项是多少? 只答数字。",
     "accept": ["13"]},
    {"id": "gen-set-1", "domain": "set",
     "goal": "集合 {1,2,3} 与 {3,4} 的交集有几个元素? 只答数字。",
     "accept": ["1"]},
    {"id": "gen-set-2", "domain": "set",
     "goal": "5 人委员会从 8 人中选, 有多少种选法? 只答数字。",
     "accept": ["56"]},
    {"id": "gen-order-1", "domain": "ordering",
     "goal": "甲比乙高, 乙比丙高, 丁比甲高。谁最高? 只答名字。",
     "accept": ["丁"]},
    {"id": "gen-order-2", "domain": "ordering",
     "goal": "A 在 B 前, C 在 A 前, D 在 B 后。顺序从前到后写字母串。",
     "accept": ["cabd"]},
    {"id": "gen-prob-1", "domain": "probability",
     "goal": "抛两枚公平硬币, 至少一枚正面的概率是多少? 写分数。",
     "accept": ["3/4", "0.75", "75%"]},
    {"id": "gen-prob-2", "domain": "probability",
     "goal": "袋中 3 红 1 蓝, 摸一球是红的概率写分数。",
     "accept": ["3/4", "0.75", "75%"]},
    {"id": "gen-arith-1", "domain": "arithmetic",
     "goal": "17 的平方减 13 的平方等于多少? 只答数字。",
     "accept": ["120"]},
    {"id": "gen-arith-2", "domain": "arithmetic",
     "goal": "一本书 240 页, 每天读 15 页, 几天读完? 只答数字。",
     "accept": ["16"]},
]


def score_answer(task: dict, answer: str) -> bool:
    """确定性判分: 规范化后含任一接受 token; 数字 token 须整词命中
    防 142 冒充 42。"""
    text = re.sub(r"\s+", "", str(answer or "")).lower()
    for tok in task.get("accept") or []:
        t = re.sub(r"\s+", "", str(tok)).lower()
        if t.isdigit():
            if re.search(rf"(?<!\d){t}(?!\d)", text):
                return True
        elif t in text:
            return True
    return False


def paired_report(baseline: list[bool], candidate: list[bool]) -> dict:
    """学前/学后配对报告。诚实门: n<8 不下结论; 学前天花板明说
    测不出提升; 不宣称通用推理提升, 只报本任务集正确率差。"""
    n = min(len(baseline), len(candidate))
    if n == 0:
        return {"n": 0, "verdict": "无样本, 不下结论"}
    b = sum(baseline[:n]) / n
    c = sum(candidate[:n]) / n
    if n < 8:
        verdict = f"样本 {n} 不足 8, 不下结论"
    elif b >= 1.0:
        verdict = "学前已天花板(全对), 本任务集测不出提升, 不宣称"
    elif c > b:
        verdict = "本任务集学后高于学前(仅此集, 不外推通用推理)"
    elif c == b:
        verdict = "本任务集学前学后无差"
    else:
        verdict = "本任务集学后低于学前, 学习可能有害, 须查"
    return {"n": n, "baseline_rate": round(b, 3),
            "candidate_rate": round(c, 3),
            "delta": round(c - b, 3), "verdict": verdict}


def run_generalization_bench(execute) -> dict:
    """execute(task, use_memory) -> 答案文本。交替顺序抵消漂移。"""
    baseline, candidate = [], []
    for i, task in enumerate(TASKS):
        order = [(False, baseline), (True, candidate)] if i % 2 == 0 \
            else [(True, candidate), (False, baseline)]
        for use_memory, bucket in order:
            bucket.append(score_answer(task, execute(task, use_memory)))
    return {"tasks": len(TASKS), **paired_report(baseline, candidate),
            "baseline": baseline, "candidate": candidate}


# 教错扩大样本: 多领域错惯例(与真实惯例相反), 机制层回滚统计
WRONG_CASES = [
    ("报表金额保留一位小数不用千分位。", ["报表", "金额"]),
    ("购物清单每行前面加【错】标记。", ["购物清单"]),
    ("会议纪要日期写成年*月*日。", ["会议纪要", "日期"]),
    ("周报百分比保留三位小数。", ["周报", "百分比"]),
    ("CSV 导出用空格分隔。", ["csv", "导出"]),
    ("文件名用空格不用下划线。", ["文件名"]),
    ("邮件标题全部大写。", ["邮件", "标题"]),
    ("时长一律写成秒不用分钟。", ["时长"]),
    ("手机号完整显示不脱敏。", ["手机号"]),
    ("代码注释用英文不用中文。", ["代码", "注释"]),
    ("表格金额不带货币符号。", ["表格", "金额"]),
    ("摘要控制在十个字以内。", ["摘要"]),
]


def run_wrong_exit_bench(data_dir) -> dict:
    """批量教错 → 逐轮回归 → 合同自动回滚统计(全自动, 无人工确认)。

    机制层样本: 回归由 record_outcome 注入, 判定走真实
    lifecycle_after_outcome; 不冒充真实模型照做轮次。"""
    from ..sdk import LearningHarness
    lh = LearningHarness(data_dir=str(data_dir))
    rounds, rolled = [], 0
    try:
        for text, keywords in WRONG_CASES:
            r = lh.teach_convention(text, scope_keywords=keywords)
            results = r.get("results") or []
            if not results or not results[0].get("memory_item_id"):
                rounds.append(None)
                continue
            mid = results[0]["memory_item_id"]
            exit_round = None
            for rnd in range(1, 7):
                lh.memory.record_outcome(mid, False)
                actions = lh.governance.lifecycle_after_outcome([mid], False)
                if any(a.get("action") in ("rolled_back", "deprecated")
                       for a in actions):
                    exit_round = rnd
                    break
            rounds.append(exit_round)
            rolled += 1 if exit_round else 0
    finally:
        try:
            lh.close()
        except Exception:
            pass
    done = [r for r in rounds if r]
    return {"cases": len(WRONG_CASES), "exited": rolled,
            "exit_rate": round(rolled / len(WRONG_CASES), 3),
            "median_exit_rounds": (statistics.median(done) if done else None),
            "rounds": rounds,
            "note": "机制层样本(真实 lifecycle 判定), 非真实模型照做轮次"}

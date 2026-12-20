# -*- coding: utf-8 -*-
"""general — 通用学习: 多类型统一记忆/检索、跨类型迁移、长期保留。

此前证据只覆盖惯例族(格式/报表)。通用学习要求同一套机制能学
不同类型的东西: 代码风格、写作偏好、故障排查、流程习惯、数据格式。
本模块把五类学习域统一到既有五类记忆与同一检索排序上:

1. 学习域分类: 候选落盘时打 domain 标签(关键词确定性分类, 不调模型),
   域映射到记忆类型, 准入仍走自动合同, 不开新通道。
2. 跨类型迁移: 抽共同原则(命名/顺序/校验/先查后改等), 把一域规则
   生成其他域的类比任务; 迁移产物仍是候选/任务, 过合同才算学会。
3. 长期保留: 间隔重复——已验证成功延展有效半衰期(上限 4 倍),
   回归缩短; 给出下次复习间隔, 久未验证的记忆排复习任务而非静默过期。
4. 通用判定: 多类型对照实验逐类判定, 全部类型胜出才称"多类型
   初步成立"; 任一类天花板/样本不足如实报, 不打包宣称通用。
"""
from __future__ import annotations

import hashlib
import math
import re

DOMAINS = {
    "code_style": {
        "label_zh": "代码风格", "memory_type": "convention",
        "keywords": ["代码", "函数", "变量", "命名", "snake_case", "camelcase",
                     "缩进", "注释", "python", "class", "def ", "重构", "lint"],
    },
    "writing": {
        "label_zh": "写作偏好", "memory_type": "preference",
        "keywords": ["写作", "文章", "标题", "段落", "语气", "措辞", "文案",
                     "报告", "邮件", "开头", "结尾", "简洁", "正式"],
    },
    "troubleshooting": {
        "label_zh": "故障排查", "memory_type": "error_lesson",
        "keywords": ["故障", "报错", "错误", "排查", "日志", "超时", "崩溃",
                     "error", "exception", "debug", "修复", "根因"],
    },
    "workflow": {
        "label_zh": "流程习惯", "memory_type": "procedure",
        "keywords": ["流程", "步骤", "先", "然后", "审批", "提交", "发布",
                     "检查清单", "顺序", "备份", "确认"],
    },
    "data_format": {
        "label_zh": "数据格式", "memory_type": "convention",
        "keywords": ["格式", "日期", "金额", "报表", "csv", "json", "字段",
                     "小数", "负数", "括号", "分隔", "单位"],
    },
}

# 跨类型共同原则: 一域规则命中原则后, 可类比到其他域
PRINCIPLES = {
    "naming": {"label_zh": "命名一致", "patterns": [r"命名|名称|叫|name|snake|标题.*格式"],
               "apply": {"code_style": "标识符按同一命名法", "writing": "标题/术语按同一叫法",
                         "data_format": "字段名按同一命名法", "workflow": "产物/分支按同一命名法",
                         "troubleshooting": "日志/告警名按同一命名法"}},
    "ordering": {"label_zh": "固定顺序", "patterns": [r"顺序|先.*后|排序|order|排列"],
                 "apply": {"code_style": "参数/导入按固定顺序", "writing": "段落按固定结构顺序",
                           "data_format": "列/字段按固定顺序", "workflow": "步骤按固定顺序执行",
                           "troubleshooting": "排查按固定顺序逐项排除"}},
    "check_first": {"label_zh": "先查后改", "patterns": [r"先查|先看|先确认|检查.*再|verify|备份.*再"],
                    "apply": {"code_style": "改代码前先跑现有测试", "writing": "改稿前先核对事实",
                              "data_format": "改数据前先校验原值", "workflow": "执行前先确认前置条件",
                              "troubleshooting": "修复前先复现并看日志"}},
    "explicit_marker": {"label_zh": "显式标记", "patterns": [r"标记|括号|前缀|后缀|标注|marker"],
                        "apply": {"code_style": "特殊情况用显式标记注释", "writing": "重点用显式标记突出",
                                  "data_format": "特殊值用显式标记区分", "workflow": "风险步骤显式标记",
                                  "troubleshooting": "异常路径显式标记日志"}},
}


def classify_domain(text: str) -> dict:
    """确定性分类: 关键词命中计数; 全零时 domain=None(不硬塞)。"""
    low = str(text or "").lower()
    scores = {d: sum(low.count(k.lower()) for k in spec["keywords"])
              for d, spec in DOMAINS.items()}
    best = max(scores, key=lambda d: scores[d])
    return {"domain": best if scores[best] > 0 else None, "scores": scores}


def domain_of(item: dict) -> str | None:
    content = item.get("content") or {}
    if content.get("domain") in DOMAINS:
        return content["domain"]
    text = " ".join(str(item.get(k) or "") for k in ("title",))
    text += " " + str(content.get("content") or content.get("title") or "")
    return classify_domain(text)["domain"]


def tag_candidate(candidate: dict) -> dict:
    """候选打学习域标签并统一记忆类型; 已有 domain 不覆盖。"""
    out = dict(candidate)
    if out.get("domain") not in DOMAINS:
        text = f"{out.get('title','')} {out.get('content','')}"
        out["domain"] = classify_domain(text)["domain"]
    if out.get("domain"):
        out.setdefault("memory_type", DOMAINS[out["domain"]]["memory_type"])
    return out


def principles_of(rule: str) -> list[str]:
    return [p for p, spec in PRINCIPLES.items()
            if any(re.search(pat, rule or "", re.I) for pat in spec["patterns"])]


def cross_type_tasks(rule: str) -> list[dict]:
    """一域规则→其他域类比任务。无共同原则时返回空并由报告明示。"""
    src = classify_domain(rule)["domain"]
    tasks = []
    for p in principles_of(rule):
        for dom, apply_text in PRINCIPLES[p]["apply"].items():
            if dom == src:
                continue
            goal = (f"跨类型迁移({PRINCIPLES[p]['label_zh']}): 已学规则「{rule}」"
                    f"来自{DOMAINS[src]['label_zh'] if src else '未知域'};"
                    f"在{DOMAINS[dom]['label_zh']}任务中应用同一原则: {apply_text}。")
            tasks.append({"task_id": "xtype-" + hashlib.sha256(goal.encode()).hexdigest()[:8],
                          "principle": p, "from_domain": src, "to_domain": dom,
                          "goal": goal, "check": f"应体现{apply_text}"})
    return tasks


def effective_half_life(base_days: float, verified: int, regressions: int) -> float:
    """间隔重复: 成功延展(对数, 上限4倍), 回归缩短(下限0.25倍)。"""
    factor = 1.0 + math.log1p(max(0, verified))
    factor /= 1.0 + 0.5 * max(0, regressions)
    return round(base_days * min(4.0, max(0.25, factor)), 1)


def retention_schedule(item: dict) -> dict:
    """下次复习间隔(天): 随已验证次数拉长 1/3/7/16/35/75。"""
    verified = int(item.get("verified_outcomes") or 0)
    intervals = [1, 3, 7, 16, 35, 75]
    idx = min(verified, len(intervals) - 1)
    from ..memory.typing import policy_for
    base = policy_for(item=item)["decay_half_life_days"]
    return {"domain": domain_of(item), "verified": verified,
            "next_review_in_days": intervals[idx],
            "effective_half_life_days": effective_half_life(
                base, verified, int(item.get("regression_count") or 0))}


def domain_coverage(memories: list[dict]) -> dict:
    out = {d: {"label_zh": s["label_zh"], "total": 0, "active": 0, "verified": 0}
           for d, s in DOMAINS.items()}
    out["unknown"] = {"label_zh": "未分类", "total": 0, "active": 0, "verified": 0}
    for m in memories or []:
        slot = out[domain_of(m) or "unknown"]
        slot["total"] += 1
        if m.get("status") == "active":
            slot["active"] += 1
        slot["verified"] += int(m.get("verified_outcomes") or 0)
    return out


def general_verdict(results: dict) -> dict:
    """results: {domain: {baseline:[pass,total], candidate:[pass,total]}}
    逐类判定; 全部胜出才称多类型初步成立。"""
    per, wins, ceilings, insufficient = {}, 0, [], []
    for dom in DOMAINS:
        r = results.get(dom)
        if not r:
            insufficient.append(dom); per[dom] = "未测"; continue
        bp, bt = r["baseline"]; cp, ct = r["candidate"]
        if bt < 4 or ct < 4:
            insufficient.append(dom); per[dom] = f"样本不足({bp}/{bt}→{cp}/{ct})"; continue
        if bp == bt:
            ceilings.append(dom); per[dom] = f"天花板({bp}/{bt}→{cp}/{ct}), 测不出"; continue
        if cp / ct > bp / bt:
            wins += 1; per[dom] = f"胜出({bp}/{bt}→{cp}/{ct})"
        else:
            per[dom] = f"未胜出({bp}/{bt}→{cp}/{ct})"
    tested = len(DOMAINS) - len(insufficient)
    if wins == len(DOMAINS):
        verdict = "多类型学习初步成立(五类全胜出; 不证明通用推理/长期保留)"
    elif wins and not ceilings and not insufficient:
        verdict = f"部分成立({wins}/{len(DOMAINS)} 类胜出)"
    else:
        verdict = f"未成立或证据不足(胜出 {wins}, 天花板 {len(ceilings)}, 未测/不足 {len(insufficient)})"
    return {"per_domain": per, "wins": wins, "tested": tested,
            "ceilings": ceilings, "insufficient": insufficient, "verdict": verdict}


def general_report(rule: str = "", memories: list[dict] | None = None) -> dict:
    memories = memories or []
    return {"domains": {d: s["label_zh"] for d, s in DOMAINS.items()},
            "coverage": domain_coverage(memories),
            "rule_domain": classify_domain(rule) if rule else None,
            "principles": principles_of(rule) if rule else [],
            "cross_type_tasks": cross_type_tasks(rule) if rule else [],
            "retention": [retention_schedule(m) for m in memories[:20]]}

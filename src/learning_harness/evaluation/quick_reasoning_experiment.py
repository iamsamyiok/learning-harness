#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reasoning_experiment.py
=========================

通用推理能力「学前测 / 学后测」真实验支持工具（设计 + 判分 + 统计对照）。

★★★ 重要声明 ★★★
- 本工具不会、也不能伪造任何真实实验结论。内置的演示数据集在代码与输出报告中
  均明确标注为 **“合成演示数据，仅用于验证程序流程，不代表任何真实被试或真实结论”**。
- 所有统计方法（配对 t 检验、Wilcoxon 符号秩检验、效应量、置信区间）均使用
  Python 3.11+ 标准库（math / random / statistics）从头实现，不依赖 scipy/numpy。
  由于标准库没有现成的 t 分布 / 正态分布分位数函数，本工具使用数值方法
  （正则化不完全贝塔函数的连分数展开）自行实现 t 分布的双侧 p 值与临界值，
  这是教科书级别的通用数值算法，不是任何第三方项目的专有代码。
- 简答题的“自动判分”**不等于人工评判**：任何自动给出的简答题分数都会在结果中
  标记 `is_human_judgment=False` 与 `needs_review=True`，并在报告中提示“需人工复核”。
- 真实使用时：请通过命令行参数传入你自己的题目蓝图与答卷 CSV；不要把内置演示数据
  的分数当作任何真实能力结论。

用法：
    python reasoning_experiment.py                      # 无参数：合成演示数据跑通全流程，打印中文报告
    python reasoning_experiment.py --export-demo-csv responses.csv  # 导出内置演示数据的答卷 CSV
    python reasoning_experiment.py --responses-csv responses.csv --items-json items.json --out-csv result.csv
    python reasoning_experiment.py --seed 2026           # 指定随机种子（分组/题序复现）

退出码：
    0 = 流程执行成功（不代表统计显著性，显著性结果本身可能是“不显著”）
    2 = 参数/数据错误（校验失败）
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import statistics
import sys
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Tuple, Optional, Any, Sequence

ASSUMPTIONS: List[str] = [
    "本工具不伪造、不假设任何真实实验结论；内置数据集为合成演示数据，仅用于验证程序流程。",
    "题目蓝图（维度/难度/题型）、评分量规关键词均为通用占位设计，不针对任何具体真实测验内容。",
    "统计方法（t 检验、Wilcoxon 符号秩检验、效应量、置信区间）使用标准库自行实现的数值近似，"
    "适用条件与近似/精确边界在各函数文档与报告中明确说明，不冒充专业统计软件的全部功能。",
    "简答题自动判分基于关键词覆盖率估分，明确标记为非人工判断，报告中会列出需人工复核的题目。",
    "随机分组与题目顺序随机化均基于用户提供或默认的随机种子，保证可复现，但种子选择本身不改变"
    "真实世界的处理效应。",
]

DEMO_DATA_DISCLAIMER = "【合成演示数据，仅用于验证程序，不代表任何真实被试或真实实验结论】"

# ---------------------------------------------------------------------------
# 题目蓝图与数据模型
# ---------------------------------------------------------------------------
DIMENSIONS: Tuple[str, ...] = ("逻辑推理", "类比推理", "数值推理", "常识推理")
DIFFICULTIES: Tuple[int, ...] = (1, 2, 3, 4, 5)
ITEM_TYPES: Tuple[str, ...] = ("single_choice", "multi_choice", "numeric", "short_answer")
GROUPS: Tuple[str, ...] = ("treatment", "control")
PHASES: Tuple[str, ...] = ("pre", "post")
MULTI_CHOICE_SCHEMES: Tuple[str, ...] = ("exact", "partial_credit")


@dataclass(frozen=True)
class Item:
    item_id: str
    form: str                      # "A"（学前）或 "B"（学后），用于保证平行卷不重题
    dimension: str
    difficulty: int
    item_type: str
    max_score: float
    correct_choice: Optional[str] = None            # single_choice 专用
    correct_choices: Optional[Tuple[str, ...]] = None  # multi_choice 专用（正确选项集合）
    option_count: Optional[int] = None               # multi_choice 专用（总选项数，用于 partial_credit 归一化）
    correct_value: Optional[float] = None            # numeric 专用
    tolerance_abs: Optional[float] = None            # numeric 专用（绝对容差）
    rubric_keywords: Optional[Tuple[str, ...]] = None  # short_answer 专用（关键词量规）

    def validate(self) -> List[str]:
        problems: List[str] = []
        if self.form not in ("A", "B"):
            problems.append(f"题目 {self.item_id} 的 form 必须是 'A' 或 'B'，实际为 {self.form!r}。")
        if self.dimension not in DIMENSIONS:
            problems.append(f"题目 {self.item_id} 的 dimension {self.dimension!r} 不在允许集合 {DIMENSIONS} 内。")
        if self.difficulty not in DIFFICULTIES:
            problems.append(f"题目 {self.item_id} 的 difficulty {self.difficulty!r} 不在允许集合 {DIFFICULTIES} 内。")
        if self.item_type not in ITEM_TYPES:
            problems.append(f"题目 {self.item_id} 的 item_type {self.item_type!r} 不在允许集合 {ITEM_TYPES} 内。")
        if self.max_score <= 0:
            problems.append(f"题目 {self.item_id} 的 max_score 必须为正数，实际为 {self.max_score}。")
        if self.item_type == "single_choice" and not self.correct_choice:
            problems.append(f"题目 {self.item_id} 是 single_choice，但未提供 correct_choice。")
        if self.item_type == "multi_choice" and not self.correct_choices:
            problems.append(f"题目 {self.item_id} 是 multi_choice，但未提供 correct_choices。")
        if self.item_type == "numeric" and self.correct_value is None:
            problems.append(f"题目 {self.item_id} 是 numeric，但未提供 correct_value。")
        if self.item_type == "short_answer" and not self.rubric_keywords:
            problems.append(f"题目 {self.item_id} 是 short_answer，但未提供 rubric_keywords。")
        return problems


def item_to_dict(item: Item) -> Dict[str, Any]:
    return asdict(item)


def item_from_dict(data: Dict[str, Any]) -> Item:
    data = dict(data)
    if data.get("correct_choices") is not None:
        data["correct_choices"] = tuple(data["correct_choices"])
    if data.get("rubric_keywords") is not None:
        data["rubric_keywords"] = tuple(data["rubric_keywords"])
    return Item(**data)


def build_demo_blueprint() -> Tuple[List[Item], List[Item]]:
    """构造内置合成演示题目蓝图：A 卷（学前）与 B 卷（学后）严格平行
    （相同的维度 x 难度 x 题型组合数量一致），但 item_id 完全不重复，
    以降低学前/学后重复做同一题带来的记忆效应。
    """
    form_a: List[Item] = []
    form_b: List[Item] = []
    counter = 0
    for dim in DIMENSIONS:
        for diff in (2, 4):  # 每个维度各出 2 个难度层级的题，演示用，非真实题库
            for itype in ITEM_TYPES:
                counter += 1
                base_id = f"{dim[:2]}{diff}{itype[:2]}{counter:02d}"
                if itype == "single_choice":
                    a = Item(f"A-{base_id}", "A", dim, diff, itype, max_score=5.0, correct_choice="B")
                    b = Item(f"B-{base_id}", "B", dim, diff, itype, max_score=5.0, correct_choice="C")
                elif itype == "multi_choice":
                    a = Item(f"A-{base_id}", "A", dim, diff, itype, max_score=5.0,
                              correct_choices=("A", "C"), option_count=4)
                    b = Item(f"B-{base_id}", "B", dim, diff, itype, max_score=5.0,
                              correct_choices=("B", "D"), option_count=4)
                elif itype == "numeric":
                    a = Item(f"A-{base_id}", "A", dim, diff, itype, max_score=5.0,
                              correct_value=42.0, tolerance_abs=0.5)
                    b = Item(f"B-{base_id}", "B", dim, diff, itype, max_score=5.0,
                              correct_value=37.0, tolerance_abs=0.5)
                else:  # short_answer
                    a = Item(f"A-{base_id}", "A", dim, diff, itype, max_score=5.0,
                              rubric_keywords=("前提", "结论", "因果"))
                    b = Item(f"B-{base_id}", "B", dim, diff, itype, max_score=5.0,
                              rubric_keywords=("假设", "推断", "证据"))
                form_a.append(a)
                form_b.append(b)
    return form_a, form_b


def validate_parallel_forms(form_a: List[Item], form_b: List[Item]) -> List[str]:
    """校验两份卷是否“平行”：题目 id 完全不重复；维度x难度x题型的分布计数一致。"""
    problems: List[str] = []
    ids_a = {it.item_id for it in form_a}
    ids_b = {it.item_id for it in form_b}
    overlap = ids_a & ids_b
    if overlap:
        problems.append(f"A 卷与 B 卷存在重复题目 id（违反不重题要求）：{sorted(overlap)}")

    def signature_counts(items: List[Item]) -> Dict[Tuple[str, int, str], int]:
        counts: Dict[Tuple[str, int, str], int] = {}
        for it in items:
            key = (it.dimension, it.difficulty, it.item_type)
            counts[key] = counts.get(key, 0) + 1
        return counts

    sig_a, sig_b = signature_counts(form_a), signature_counts(form_b)
    if sig_a != sig_b:
        problems.append(f"A 卷与 B 卷的维度x难度x题型分布不一致：A={sig_a} B={sig_b}")
    return problems


# ---------------------------------------------------------------------------
# 被试、随机分组、题目顺序随机化
# ---------------------------------------------------------------------------
def assign_groups(subject_ids: Sequence[str], seed: int, treatment_ratio: float = 0.5) -> Dict[str, str]:
    """随机分组为 treatment / control，基于种子可复现。

    为保证“相同种子 -> 相同分组”不受调用方传入顺序影响，内部先对 subject_ids 去重排序，
    再用种子驱动的随机数生成器打乱。
    """
    if not (0.0 < treatment_ratio < 1.0):
        raise ValueError(f"treatment_ratio 必须在 (0,1) 区间内，实际为 {treatment_ratio}")
    ids = sorted(set(subject_ids))
    rng = random.Random(seed)
    rng.shuffle(ids)
    n_treatment = round(len(ids) * treatment_ratio)
    return {sid: ("treatment" if i < n_treatment else "control") for i, sid in enumerate(ids)}


def randomize_item_order(items: Sequence[Item], seed: int, subject_id: str, phase: str) -> List[Item]:
    """按被试 id + 学前/学后阶段派生独立但可复现的子种子，随机化题目呈现顺序。"""
    sub_seed = f"{seed}:{subject_id}:{phase}"
    rng = random.Random(sub_seed)
    order = list(items)
    rng.shuffle(order)
    return order


# ---------------------------------------------------------------------------
# 答卷记录
# ---------------------------------------------------------------------------
@dataclass
class ResponseRecord:
    subject_id: str
    phase: str              # "pre" | "post"
    item_id: str
    raw_answer: str          # single_choice: "B"; multi_choice: "A;C"; numeric: "41.8"; short_answer: 自由文本
    manual_score: Optional[float] = None   # 简答题人工评分（若提供，优先于自动关键词估分）
    missing: bool = False     # 缺失/缺考标记


# ---------------------------------------------------------------------------
# 判分
# ---------------------------------------------------------------------------
@dataclass
class ItemScoreResult:
    item_id: str
    dimension: str
    item_type: str
    raw_score: float
    max_score: float
    method: str
    rationale: str
    is_human_judgment: bool
    needs_review: bool


def score_single_choice(response: ResponseRecord, item: Item) -> ItemScoreResult:
    correct = (response.raw_answer or "").strip().upper() == (item.correct_choice or "").strip().upper()
    score = item.max_score if correct else 0.0
    rationale = f"单选题：作答={response.raw_answer!r}，标准答案={item.correct_choice!r}，{'匹配' if correct else '不匹配'}"
    return ItemScoreResult(item.item_id, item.dimension, item.item_type, score, item.max_score,
                            method="objective_exact_match", rationale=rationale,
                            is_human_judgment=False, needs_review=False)


def _parse_multi_answer(raw_answer: str) -> Tuple[str, ...]:
    if not raw_answer:
        return tuple()
    parts = [p.strip().upper() for p in raw_answer.replace(",", ";").split(";") if p.strip()]
    return tuple(sorted(set(parts)))


def score_multi_choice(response: ResponseRecord, item: Item, scheme: str = "exact") -> ItemScoreResult:
    if scheme not in MULTI_CHOICE_SCHEMES:
        raise ValueError(f"未知的多选题判分方案：{scheme!r}，允许值：{MULTI_CHOICE_SCHEMES}")
    selected = set(_parse_multi_answer(response.raw_answer))
    correct = set(c.upper() for c in (item.correct_choices or ()))

    if scheme == "exact":
        is_correct = selected == correct
        score = item.max_score if is_correct else 0.0
        rationale = f"多选题（全对判分）：作答={sorted(selected)}，标准答案={sorted(correct)}"
    else:  # partial_credit
        if not correct:
            raise ValueError(f"题目 {item.item_id} 未定义 correct_choices，无法使用 partial_credit 方案")
        n_correct_total = len(correct)
        hit = len(selected & correct)
        wrong = len(selected - correct)
        raw_fraction = max(0.0, (hit - wrong)) / n_correct_total
        score = raw_fraction * item.max_score
        rationale = (f"多选题（部分给分）：命中正确项 {hit}/{n_correct_total}，"
                     f"选错项 {wrong}，得分比例 max(0,命中-选错)/正确项数={raw_fraction:.3f}")

    return ItemScoreResult(item.item_id, item.dimension, item.item_type, score, item.max_score,
                            method=f"objective_multi_choice_{scheme}", rationale=rationale,
                            is_human_judgment=False, needs_review=False)


def score_numeric(response: ResponseRecord, item: Item) -> ItemScoreResult:
    tol = item.tolerance_abs if item.tolerance_abs is not None else 0.0
    try:
        value = float(response.raw_answer)
        parse_ok = True
    except (TypeError, ValueError):
        value = None
        parse_ok = False

    if not parse_ok:
        return ItemScoreResult(item.item_id, item.dimension, item.item_type, 0.0, item.max_score,
                                method="objective_numeric_tolerance",
                                rationale=f"数值题：作答 {response.raw_answer!r} 无法解析为数字，记 0 分",
                                is_human_judgment=False, needs_review=True)

    diff = abs(value - item.correct_value)
    correct = diff <= tol + 1e-9
    score = item.max_score if correct else 0.0
    rationale = (f"数值题：作答={value}，标准答案={item.correct_value}，容差=±{tol}，"
                 f"绝对误差={diff:.4f}，{'在容差内' if correct else '超出容差'}")
    return ItemScoreResult(item.item_id, item.dimension, item.item_type, score, item.max_score,
                            method="objective_numeric_tolerance", rationale=rationale,
                            is_human_judgment=False, needs_review=False)


def score_short_answer(response: ResponseRecord, item: Item) -> ItemScoreResult:
    """简答题判分：
    - 若提供人工评分（response.manual_score 非空），直接采用，标记为人工判断。
    - 否则使用关键词覆盖率自动估分，明确标记为“非人工判断”，并要求人工复核。
    """
    if response.manual_score is not None:
        score = max(0.0, min(float(response.manual_score), item.max_score))
        rationale = f"简答题：采用人工评分 {response.manual_score}（已截断到 [0, {item.max_score}]）"
        return ItemScoreResult(item.item_id, item.dimension, item.item_type, score, item.max_score,
                                method="human_rubric_score", rationale=rationale,
                                is_human_judgment=True, needs_review=False)

    text = (response.raw_answer or "").strip()
    keywords = item.rubric_keywords or tuple()
    if not keywords:
        return ItemScoreResult(item.item_id, item.dimension, item.item_type, 0.0, item.max_score,
                                method="auto_keyword_estimate",
                                rationale="简答题：题目未配置量规关键词，自动估分记 0，需人工复核",
                                is_human_judgment=False, needs_review=True)

    matched = [kw for kw in keywords if kw in text]
    fraction = len(matched) / len(keywords)
    score = fraction * item.max_score
    rationale = (f"简答题：自动关键词覆盖估分（非人工判断），命中关键词 {matched}（{len(matched)}/{len(keywords)}），"
                 f"得分比例={fraction:.3f}。此分数仅供参考，必须人工复核后才可用于正式结论。")
    return ItemScoreResult(item.item_id, item.dimension, item.item_type, score, item.max_score,
                            method="auto_keyword_estimate", rationale=rationale,
                            is_human_judgment=False, needs_review=True)


def score_item(item: Item, response: ResponseRecord, multi_choice_scheme: str = "exact") -> ItemScoreResult:
    if response.missing or response.raw_answer is None or (
        response.manual_score is None and response.raw_answer == "" and item.item_type != "short_answer"
    ):
        return ItemScoreResult(item.item_id, item.dimension, item.item_type, 0.0, item.max_score,
                                method="missing", rationale="缺失作答，记 0 分（缺失数据策略：计为 0 并在报告中单独统计缺失率）",
                                is_human_judgment=False, needs_review=False)
    if item.item_type == "single_choice":
        return score_single_choice(response, item)
    if item.item_type == "multi_choice":
        return score_multi_choice(response, item, scheme=multi_choice_scheme)
    if item.item_type == "numeric":
        return score_numeric(response, item)
    if item.item_type == "short_answer":
        return score_short_answer(response, item)
    raise ValueError(f"未知题型：{item.item_type!r}")


# ---------------------------------------------------------------------------
# 单份试卷汇总
# ---------------------------------------------------------------------------
@dataclass
class TestResult:
    subject_id: str
    phase: str
    item_results: List[ItemScoreResult]
    total_score: float
    max_total: float
    percentage: float
    dimension_scores: Dict[str, Tuple[float, float]]
    needs_review_items: List[str]


def aggregate_test_result(subject_id: str, phase: str, item_results: List[ItemScoreResult]) -> TestResult:
    total = sum(r.raw_score for r in item_results)
    max_total = sum(r.max_score for r in item_results)
    pct = (total / max_total * 100.0) if max_total > 0 else 0.0
    dim_scores: Dict[str, List[float]] = {}
    for r in item_results:
        dim_scores.setdefault(r.dimension, [0.0, 0.0])
        dim_scores[r.dimension][0] += r.raw_score
        dim_scores[r.dimension][1] += r.max_score
    dim_scores_t = {k: (v[0], v[1]) for k, v in dim_scores.items()}
    needs_review = [r.item_id for r in item_results if r.needs_review]
    return TestResult(subject_id, phase, item_results, total, max_total, pct, dim_scores_t, needs_review)


# ---------------------------------------------------------------------------
# 数值工具：正则化不完全贝塔函数 -> t 分布双侧 p 值 / 临界值
# （标准数值分析教材中的通用连分数算法，自行实现，不依赖第三方库）
# ---------------------------------------------------------------------------
def _betacf(a: float, b: float, x: float, max_iter: int = 200, eps: float = 1e-12) -> float:
    """不完全贝塔函数的连分数展开（Lentz 算法），返回连分数部分的值。"""
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < eps:
        d = eps
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < eps:
            d = eps
        c = 1.0 + aa / c
        if abs(c) < eps:
            c = eps
        d = 1.0 / d
        h *= d * c

        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < eps:
            d = eps
        c = 1.0 + aa / c
        if abs(c) < eps:
            c = eps
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-10:
            break
    return h


def regularized_incomplete_beta(a: float, b: float, x: float) -> float:
    """计算正则化不完全贝塔函数 I_x(a, b)，x ∈ [0, 1]。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_beta = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    front = math.exp(ln_beta + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    else:
        return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def student_t_two_sided_p(t_abs: float, df: float) -> float:
    """标准 t 分布双侧检验 p 值（|T| >= |t_abs| 的概率），df 为自由度。

    数学关系：p = I_x(df/2, 1/2)，其中 x = df / (df + t_abs^2)。
    适用条件：df >= 1；当样本近似服从正态分布、差值独立同分布时该检验有效。
    """
    if df < 1:
        raise ValueError("自由度 df 必须 >= 1")
    t_abs = abs(t_abs)
    x = df / (df + t_abs * t_abs)
    return regularized_incomplete_beta(df / 2.0, 0.5, x)


def student_t_critical_value(df: float, alpha_two_sided: float = 0.05,
                              lo: float = 0.0, hi: float = 1000.0, tol: float = 1e-8) -> float:
    """用二分法求双侧显著性水平 alpha 对应的 t 临界值（p(t_crit)=alpha，p 关于 t 单调递减）。"""
    if not (0.0 < alpha_two_sided < 1.0):
        raise ValueError("alpha_two_sided 必须在 (0,1) 区间内")
    f_lo = student_t_two_sided_p(lo, df) - alpha_two_sided
    f_hi = student_t_two_sided_p(hi, df) - alpha_two_sided
    if f_lo * f_hi > 0:
        raise ValueError("二分法初始区间未能夹住根，请检查 df/alpha 或扩大 hi")
    for _ in range(200):
        mid = (lo + hi) / 2.0
        f_mid = student_t_two_sided_p(mid, df) - alpha_two_sided
        if abs(f_mid) < tol or (hi - lo) < tol:
            return mid
        if f_lo * f_mid <= 0:
            hi = mid
            f_hi = f_mid
        else:
            lo = mid
            f_lo = f_mid
    return (lo + hi) / 2.0


def standard_normal_two_sided_p(z_abs: float) -> float:
    """标准正态分布双侧 p 值，使用 erfc（math 标准库自带）精确计算，无需近似。"""
    return math.erfc(abs(z_abs) / math.sqrt(2.0))


# ---------------------------------------------------------------------------
# 效应量 / 增益
# ---------------------------------------------------------------------------
def individual_gain(pre: float, post: float) -> float:
    return post - pre


def normalized_gain(pre: float, post: float, max_score: float) -> Optional[float]:
    """Hake 标准化增益（normalized gain）：
        若 post >= pre： g = (post - pre) / (max_score - pre)   （归一化到距满分的剩余空间）
        若 post <  pre： g = (post - pre) / pre                  （相对于学前分数的退步比例）
    边界：当 pre == max_score 且 post == pre（满分-满分）时增益在数学上未定义，返回 None
    并建议在报告中单独列为“天花板效应，无法计算标准化增益”。
    当 pre == 0 且 post < pre 的分支（理论上 post 不能小于 0 且小于 pre=0，不会出现）。
    """
    if max_score <= 0:
        raise ValueError("max_score 必须为正数")
    if pre > max_score or post > max_score or pre < 0 or post < 0:
        raise ValueError("pre/post 分数必须在 [0, max_score] 区间内")
    if post >= pre:
        denom = max_score - pre
        if denom <= 1e-9:
            return None  # 天花板效应：学前已满分，无法再提升
        return (post - pre) / denom
    else:
        denom = pre
        if denom <= 1e-9:
            return 0.0  # pre=0 时理论上不会出现 post<pre，这里仅做防御
        return (post - pre) / denom


def cohens_dz(differences: Sequence[float]) -> Optional[float]:
    """配对设计的效应量 Cohen's dz = mean(diff) / sd(diff)。样本量 < 2 或差值标准差为 0 时返回 None。"""
    if len(differences) < 2:
        return None
    sd = statistics.stdev(differences)
    if sd <= 1e-12:
        return None
    return statistics.mean(differences) / sd


def cohens_d_between_groups(sample1: Sequence[float], sample2: Sequence[float]) -> Optional[float]:
    """两独立样本的 Cohen's d（使用合并标准差 pooled SD）。任一样本量 < 2 或合并方差为 0 时返回 None。"""
    n1, n2 = len(sample1), len(sample2)
    if n1 < 2 or n2 < 2:
        return None
    s1, s2 = statistics.stdev(sample1), statistics.stdev(sample2)
    pooled_var = ((n1 - 1) * s1 ** 2 + (n2 - 1) * s2 ** 2) / (n1 + n2 - 2)
    if pooled_var <= 1e-12:
        return None
    pooled_sd = math.sqrt(pooled_var)
    return (statistics.mean(sample1) - statistics.mean(sample2)) / pooled_sd


# ---------------------------------------------------------------------------
# 配对 t 检验
# ---------------------------------------------------------------------------
@dataclass
class TTestResult:
    n: int
    mean_diff: float
    sd_diff: Optional[float]
    t_stat: Optional[float]
    df: Optional[int]
    p_value: Optional[float]
    ci_95: Optional[Tuple[float, float]]
    warnings: List[str]


def paired_t_test(pre: Sequence[float], post: Sequence[float]) -> TTestResult:
    if len(pre) != len(post):
        raise ValueError("pre 与 post 的样本量必须相等（配对设计）")
    n = len(pre)
    warnings: List[str] = []
    diffs = [b - a for a, b in zip(pre, post)]

    if n < 2:
        warnings.append(f"样本量 n={n} 过小（<2），无法估计标准差/t 统计量，结果仅供参考，不应解读为显著或不显著。")
        return TTestResult(n, statistics.mean(diffs) if diffs else 0.0, None, None, None, None, None, warnings)

    mean_diff = statistics.mean(diffs)
    sd_diff = statistics.stdev(diffs)
    if sd_diff <= 1e-12:
        warnings.append("差值标准差为 0（所有被试增益完全相同），t 统计量退化为无穷大/未定义，不应据此宣称统计显著。")
        return TTestResult(n, mean_diff, 0.0, None, n - 1, None, None, warnings)

    if n < 5:
        warnings.append(f"样本量 n={n} 偏小，正态性假设难以验证，t 检验结果需谨慎解读，建议结合 Wilcoxon 符号秩检验一起看。")

    df = n - 1
    t_stat = mean_diff / (sd_diff / math.sqrt(n))
    p_value = student_t_two_sided_p(t_stat, df)
    t_crit = student_t_critical_value(df, alpha_two_sided=0.05)
    margin = t_crit * sd_diff / math.sqrt(n)
    ci = (mean_diff - margin, mean_diff + margin)

    return TTestResult(n, mean_diff, sd_diff, t_stat, df, p_value, ci, warnings)


# ---------------------------------------------------------------------------
# Wilcoxon 符号秩检验
# ---------------------------------------------------------------------------
@dataclass
class WilcoxonResult:
    n_effective: int          # 去除差值为 0 的样本后的有效样本量
    n_zero_dropped: int
    w_plus: float
    w_minus: float
    method: str                # "exact" | "normal_approx"
    p_value: Optional[float]
    warnings: List[str]


def _exact_wilcoxon_null_distribution(n: int) -> List[int]:
    """用动态规划枚举 n 个秩 {1,...,n} 的所有 2^n 个正负号组合，统计正秩之和的分布
    （零假设：差值分布关于 0 对称，每个秩独立等概率取正负号）。
    返回长度为 n*(n+1)/2 + 1 的计数数组，下标为正秩和，值为该和出现的组合数。
    仅用于小样本（建议 n<=20），否则组合数增长过快，应改用正态近似。
    """
    max_sum = n * (n + 1) // 2
    dp = [0] * (max_sum + 1)
    dp[0] = 1
    for rank in range(1, n + 1):
        new_dp = [0] * (max_sum + 1)
        for s in range(max_sum + 1):
            if dp[s] == 0:
                continue
            new_dp[s] += dp[s]            # 该秩取负号
            if s + rank <= max_sum:
                new_dp[s + rank] += dp[s]  # 该秩取正号
        dp = new_dp
    return dp


def wilcoxon_signed_rank_test(pre: Sequence[float], post: Sequence[float],
                               exact_threshold: int = 20) -> WilcoxonResult:
    """Wilcoxon 符号秩检验（配对，双侧）。

    方法选择：
        - 去除差值为 0 的样本后，有效样本量 n_effective <= exact_threshold 且不存在结序（ties）时，
          使用基于动态规划的“精确”零假设分布（枚举每个秩的正负号组合），给出精确双侧 p 值。
        - 否则使用正态近似（含连续性校正，若存在结序则做 tie correction 的方差调整），
          仅在 n_effective 较大、结序不太多时近似较为可靠；小样本 + 大量结序时该近似会偏粗略，
          结果中会给出警告。
    """
    if len(pre) != len(post):
        raise ValueError("pre 与 post 的样本量必须相等（配对设计）")
    warnings: List[str] = []
    diffs = [b - a for a, b in zip(pre, post)]
    nonzero = [d for d in diffs if abs(d) > 1e-12]
    n_zero = len(diffs) - len(nonzero)
    n = len(nonzero)

    if n == 0:
        warnings.append("所有差值均为 0（或样本为空），无法进行 Wilcoxon 检验。")
        return WilcoxonResult(0, n_zero, 0.0, 0.0, "undefined", None, warnings)

    abs_diffs = sorted(range(n), key=lambda i: abs(nonzero[i]))
    # 计算秩（处理结序：相同绝对值取平均秩）
    ranks = [0.0] * n
    i = 0
    has_ties = False
    sorted_abs = sorted(abs(nonzero[i]) for i in range(n))
    idx_sorted = sorted(range(n), key=lambda i: abs(nonzero[i]))
    pos = 0
    while pos < n:
        j = pos
        while j + 1 < n and abs(nonzero[idx_sorted[j + 1]]) == abs(nonzero[idx_sorted[pos]]):
            j += 1
        if j > pos:
            has_ties = True
        avg_rank = (pos + 1 + j + 1) / 2.0
        for k in range(pos, j + 1):
            ranks[idx_sorted[k]] = avg_rank
        pos = j + 1

    w_plus = sum(r for r, d in zip(ranks, nonzero) if d > 0)
    w_minus = sum(r for r, d in zip(ranks, nonzero) if d < 0)

    if n_zero > 0:
        warnings.append(f"有 {n_zero} 个样本学前学后差值为 0，已从 Wilcoxon 检验中剔除（标准处理方式）。")

    if n <= exact_threshold and not has_ties:
        dist = _exact_wilcoxon_null_distribution(n)
        total = sum(dist)
        w_obs = w_plus
        # 双侧 p 值：P(W+ <= min(w_obs, n(n+1)/2-w_obs)) * 2，但更稳妥的做法是直接对称累加两尾
        max_sum = n * (n + 1) // 2
        w_obs_int = int(round(w_obs))
        lower_tail = sum(dist[: w_obs_int + 1]) if w_obs_int <= max_sum else total
        upper_tail = sum(dist[w_obs_int:]) if w_obs_int <= max_sum else 0
        one_tail = min(lower_tail, upper_tail)
        p_value = min(1.0, 2.0 * one_tail / total)
        return WilcoxonResult(n, n_zero, w_plus, w_minus, "exact", p_value, warnings)
    else:
        if has_ties:
            warnings.append("检测到结序（并列秩），精确分布假设不再严格成立，改用含结序校正的正态近似方法。")
        if n > exact_threshold:
            warnings.append(f"有效样本量 n={n} 超过精确法阈值 {exact_threshold}，改用正态近似方法（含连续性校正）。")

        mean_w = n * (n + 1) / 4.0
        # 结序校正项
        tie_groups: Dict[float, int] = {}
        for r in ranks:
            tie_groups[r] = tie_groups.get(r, 0) + 1
        tie_correction = sum(t ** 3 - t for t in tie_groups.values())
        var_w = (n * (n + 1) * (2 * n + 1) - tie_correction / 2.0) / 24.0
        if var_w <= 1e-12:
            warnings.append("方差估计退化为 0，无法计算正态近似 p 值。")
            return WilcoxonResult(n, n_zero, w_plus, w_minus, "normal_approx", None, warnings)
        sd_w = math.sqrt(var_w)
        # 连续性校正
        if w_plus > mean_w:
            z = (w_plus - mean_w - 0.5) / sd_w
        else:
            z = (w_plus - mean_w + 0.5) / sd_w
        p_value = standard_normal_two_sided_p(z)
        return WilcoxonResult(n, n_zero, w_plus, w_minus, "normal_approx", p_value, warnings)


# ---------------------------------------------------------------------------
# 缺失数据处理策略
# ---------------------------------------------------------------------------
@dataclass
class PairedSample:
    subject_ids: List[str]
    pre_scores: List[float]
    post_scores: List[float]
    dropped_subjects: List[str]   # 因缺失 pre 或 post 而被剔除的被试


def build_paired_sample(results: Dict[Tuple[str, str], TestResult], subject_ids: Sequence[str],
                         missing_strategy: str = "complete_case") -> PairedSample:
    """从 {(subject_id, phase): TestResult} 中构造配对样本。

    missing_strategy:
        - "complete_case"（默认）：只保留同时具备 pre 与 post 结果的被试，缺失的被试记录在 dropped_subjects。
    （标准库实现范围内暂只提供 complete_case 策略；更复杂的插补方法超出标准库数值能力，
    刻意不实现以避免给出看似精确实则缺乏依据的估计值。）
    """
    if missing_strategy != "complete_case":
        raise ValueError(f"暂不支持的缺失数据策略：{missing_strategy!r}（当前仅支持 'complete_case'）")

    ids, pres, posts, dropped = [], [], [], []
    for sid in subject_ids:
        pre_r = results.get((sid, "pre"))
        post_r = results.get((sid, "post"))
        if pre_r is None or post_r is None:
            dropped.append(sid)
            continue
        ids.append(sid)
        pres.append(pre_r.total_score)
        posts.append(post_r.total_score)
    return PairedSample(ids, pres, posts, dropped)


# ---------------------------------------------------------------------------
# CSV 导入 / 导出
# ---------------------------------------------------------------------------
RESPONSE_CSV_FIELDS = ["subject_id", "phase", "item_id", "raw_answer", "manual_score", "missing"]


def responses_to_csv_text(responses: List[ResponseRecord]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=RESPONSE_CSV_FIELDS)
    writer.writeheader()
    for r in responses:
        writer.writerow({
            "subject_id": r.subject_id,
            "phase": r.phase,
            "item_id": r.item_id,
            "raw_answer": r.raw_answer,
            "manual_score": "" if r.manual_score is None else r.manual_score,
            "missing": "1" if r.missing else "0",
        })
    return buf.getvalue()


@dataclass
class CsvValidationReport:
    ok: bool
    problems: List[str]


def validate_responses(responses: List[ResponseRecord], known_item_ids: set,
                        expected_subject_ids: Optional[set] = None) -> CsvValidationReport:
    problems: List[str] = []
    seen_keys = set()
    for r in responses:
        if r.phase not in PHASES:
            problems.append(f"未知 phase：{r.phase!r}（被试 {r.subject_id}，题目 {r.item_id}）")
        if r.item_id not in known_item_ids:
            problems.append(f"未知题号：{r.item_id!r}（被试 {r.subject_id}）")
        key = (r.subject_id, r.phase, r.item_id)
        if key in seen_keys:
            problems.append(f"重复答卷记录（subject_id, phase, item_id 重复）：{key}")
        seen_keys.add(key)
        if r.manual_score is not None and r.manual_score < 0:
            problems.append(f"越界分数：被试 {r.subject_id} 题目 {r.item_id} 的 manual_score={r.manual_score} 为负数")

    if expected_subject_ids is not None:
        by_subject_phase: Dict[str, set] = {}
        for r in responses:
            by_subject_phase.setdefault(r.subject_id, set()).add(r.phase)
        for sid in expected_subject_ids:
            phases = by_subject_phase.get(sid, set())
            if phases != set(PHASES):
                missing_phases = set(PHASES) - phases
                if missing_phases:
                    problems.append(f"被试 {sid} 缺少阶段数据：{sorted(missing_phases)}（学前/学后配对不完整）")

    return CsvValidationReport(ok=(len(problems) == 0), problems=problems)


def parse_responses_csv(text: str) -> List[ResponseRecord]:
    reader = csv.DictReader(io.StringIO(text))
    records: List[ResponseRecord] = []
    required = {"subject_id", "phase", "item_id", "raw_answer"}
    if reader.fieldnames is None or not required.issubset(set(reader.fieldnames)):
        raise ValueError(f"CSV 缺少必需列，至少需要：{sorted(required)}，实际列：{reader.fieldnames}")
    for row in reader:
        manual_score = row.get("manual_score")
        manual_score_val = float(manual_score) if manual_score not in (None, "",) else None
        missing_raw = (row.get("missing") or "0").strip()
        missing = missing_raw in ("1", "true", "True", "是")
        records.append(ResponseRecord(
            subject_id=row["subject_id"],
            phase=row["phase"],
            item_id=row["item_id"],
            raw_answer=row.get("raw_answer", ""),
            manual_score=manual_score_val,
            missing=missing,
        ))
    return records


SUMMARY_CSV_FIELDS = ["subject_id", "group", "phase", "total_score", "max_total", "percentage",
                       "needs_review_items"]


def summaries_to_csv_text(summaries: List[Tuple[TestResult, str]]) -> str:
    """summaries: [(TestResult, group_label), ...]"""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=SUMMARY_CSV_FIELDS)
    writer.writeheader()
    for tr, group in summaries:
        writer.writerow({
            "subject_id": tr.subject_id,
            "group": group,
            "phase": tr.phase,
            "total_score": f"{tr.total_score:.4f}",
            "max_total": f"{tr.max_total:.4f}",
            "percentage": f"{tr.percentage:.2f}",
            "needs_review_items": ";".join(tr.needs_review_items),
        })
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 合成演示数据生成（必须明确标注为演示数据）
# ---------------------------------------------------------------------------
def generate_demo_dataset(seed: int = 42, n_subjects: int = 20) -> Tuple[List[Item], List[Item], List[str], Dict[str, str], List[ResponseRecord]]:
    """生成内置合成演示数据集：{disclaimer}

    返回 (form_a_items, form_b_items, subject_ids, group_assignment, responses)
    """.format(disclaimer=DEMO_DATA_DISCLAIMER)
    form_a, form_b = build_demo_blueprint()
    subject_ids = [f"S{idx:03d}" for idx in range(1, n_subjects + 1)]
    groups = assign_groups(subject_ids, seed=seed, treatment_ratio=0.5)

    rng = random.Random(f"responses:{seed}")
    responses: List[ResponseRecord] = []

    def simulate_answer(item: Item, ability: float) -> Tuple[str, Optional[float]]:
        """ability in [0,1] 越高越可能答对；仅用于生成演示数据，不代表任何真实被试能力。"""
        correct_prob = 0.25 + 0.65 * ability
        is_correct = rng.random() < correct_prob
        if item.item_type == "single_choice":
            return (item.correct_choice if is_correct else rng.choice(["A", "B", "C", "D"])), None
        if item.item_type == "multi_choice":
            if is_correct:
                return ";".join(item.correct_choices), None
            pool = ["A", "B", "C", "D"][: item.option_count or 4]
            wrong = rng.sample(pool, k=min(2, len(pool)))
            return ";".join(wrong), None
        if item.item_type == "numeric":
            value = item.correct_value if is_correct else item.correct_value + rng.choice([-5, -3, 3, 5])
            return f"{value}", None
        # short_answer：演示数据直接给“人工分”，避免把自动估分冒充结论
        manual = round(item.max_score * (0.3 + 0.7 * ability) * (1.0 if is_correct else 0.6), 1)
        return "（演示用自由文本作答，已由演示脚本直接给定人工分）", min(manual, item.max_score)

    for sid in subject_ids:
        group = groups[sid]
        # 处理组在学后测的能力有一个正向提升；对照组提升较小，带一些随机噪声
        base_ability = 0.3 + 0.4 * rng.random()
        pre_items = randomize_item_order(form_a, seed, sid, "pre")
        for item in pre_items:
            answer, manual = simulate_answer(item, base_ability)
            responses.append(ResponseRecord(sid, "pre", item.item_id, answer, manual_score=manual))

        gain = (0.20 + 0.10 * rng.random()) if group == "treatment" else (0.03 + 0.08 * rng.random())
        post_ability = min(1.0, base_ability + gain)
        post_items = randomize_item_order(form_b, seed, sid, "post")
        for item in post_items:
            answer, manual = simulate_answer(item, post_ability)
            responses.append(ResponseRecord(sid, "post", item.item_id, answer, manual_score=manual))

    return form_a, form_b, subject_ids, groups, responses


# ---------------------------------------------------------------------------
# 完整流程编排
# ---------------------------------------------------------------------------
@dataclass
class ExperimentReport:
    n_subjects: int
    n_dropped: int
    dropped_subjects: List[str]
    group_counts: Dict[str, int]
    group_stats: Dict[str, Dict[str, Any]]
    gain_stats: Dict[str, Any]
    t_test: TTestResult
    wilcoxon: WilcoxonResult
    between_group_d: Optional[float]
    needs_review_count: int
    warnings: List[str]


def run_full_pipeline(
    form_a: List[Item], form_b: List[Item], subject_ids: List[str], groups: Dict[str, str],
    responses: List[ResponseRecord], multi_choice_scheme: str = "exact",
) -> Tuple[Dict[Tuple[str, str], TestResult], ExperimentReport]:
    items_by_id: Dict[str, Item] = {it.item_id: it for it in form_a + form_b}

    by_subject_phase: Dict[Tuple[str, str], List[ResponseRecord]] = {}
    for r in responses:
        by_subject_phase.setdefault((r.subject_id, r.phase), []).append(r)

    results: Dict[Tuple[str, str], TestResult] = {}
    needs_review_count = 0
    for (sid, phase), recs in by_subject_phase.items():
        item_results = []
        for r in recs:
            item = items_by_id.get(r.item_id)
            if item is None:
                continue  # 未知题号已由 validate_responses 负责报告，这里跳过以避免崩溃
            sr = score_item(item, r, multi_choice_scheme=multi_choice_scheme)
            item_results.append(sr)
            if sr.needs_review:
                needs_review_count += 1
        results[(sid, phase)] = aggregate_test_result(sid, phase, item_results)

    paired = build_paired_sample(results, subject_ids)
    warnings: List[str] = []
    if paired.dropped_subjects:
        warnings.append(f"以下被试因学前/学后数据不完整被剔除（complete_case 策略）：{paired.dropped_subjects}")

    group_counts = {g: 0 for g in GROUPS}
    group_pre: Dict[str, List[float]] = {g: [] for g in GROUPS}
    group_post: Dict[str, List[float]] = {g: [] for g in GROUPS}
    for sid, pre_s, post_s in zip(paired.subject_ids, paired.pre_scores, paired.post_scores):
        g = groups.get(sid, "unknown")
        if g not in group_counts:
            continue
        group_counts[g] += 1
        group_pre[g].append(pre_s)
        group_post[g].append(post_s)

    group_stats: Dict[str, Dict[str, Any]] = {}
    for g in GROUPS:
        pre_list, post_list = group_pre[g], group_post[g]
        stats_entry: Dict[str, Any] = {"n": len(pre_list)}
        if len(pre_list) >= 2:
            stats_entry["pre_mean"] = statistics.mean(pre_list)
            stats_entry["pre_sd"] = statistics.stdev(pre_list)
            stats_entry["post_mean"] = statistics.mean(post_list)
            stats_entry["post_sd"] = statistics.stdev(post_list)
        else:
            stats_entry["warning"] = f"{g} 组样本量 n={len(pre_list)} < 2，无法计算标准差"
        group_stats[g] = stats_entry

    max_total_ref = None
    for tr in results.values():
        max_total_ref = tr.max_total
        break
    gain_values = [post - pre for pre, post in zip(paired.pre_scores, paired.post_scores)]
    norm_gains = []
    ceiling_subjects = []
    for sid, pre_s, post_s in zip(paired.subject_ids, paired.pre_scores, paired.post_scores):
        ng = normalized_gain(pre_s, post_s, max_total_ref) if max_total_ref else None
        if ng is None:
            ceiling_subjects.append(sid)
        else:
            norm_gains.append(ng)
    gain_stats = {
        "raw_gain_mean": statistics.mean(gain_values) if gain_values else None,
        "raw_gain_sd": statistics.stdev(gain_values) if len(gain_values) >= 2 else None,
        "normalized_gain_mean": statistics.mean(norm_gains) if norm_gains else None,
        "ceiling_effect_subjects": ceiling_subjects,
        "cohens_dz": cohens_dz(gain_values),
    }

    t_result = paired_t_test(paired.pre_scores, paired.post_scores)
    w_result = wilcoxon_signed_rank_test(paired.pre_scores, paired.post_scores)

    between_d = None
    if len(group_post["treatment"]) >= 2 and len(group_post["control"]) >= 2:
        treat_gain = [b - a for a, b in zip(group_pre["treatment"], group_post["treatment"])]
        control_gain = [b - a for a, b in zip(group_pre["control"], group_post["control"])]
        between_d = cohens_d_between_groups(treat_gain, control_gain)

    report = ExperimentReport(
        n_subjects=len(paired.subject_ids),
        n_dropped=len(paired.dropped_subjects),
        dropped_subjects=paired.dropped_subjects,
        group_counts={g: group_counts[g] for g in GROUPS},
        group_stats=group_stats,
        gain_stats=gain_stats,
        t_test=t_result,
        wilcoxon=w_result,
        between_group_d=between_d,
        needs_review_count=needs_review_count,
        warnings=warnings + t_result.warnings + w_result.warnings,
    )
    return results, report


# ---------------------------------------------------------------------------
# 中文报告渲染
# ---------------------------------------------------------------------------
def render_chinese_report(report: ExperimentReport, is_demo: bool) -> str:
    lines: List[str] = []
    a = lines.append
    a("# 学前/学后对照实验 —— 分析报告\n")
    if is_demo:
        a(f"> {DEMO_DATA_DISCLAIMER}\n")
    a("## 假设声明\n")
    for i, item in enumerate(ASSUMPTIONS, start=1):
        a(f"{i}. {item}")
    a("")

    a("## 样本概况\n")
    a(f"- 有效配对样本数（学前学后均完整）：{report.n_subjects}")
    a(f"- 因缺失被剔除的被试数：{report.n_dropped}" + (f"（{report.dropped_subjects}）" if report.dropped_subjects else ""))
    a(f"- 分组样本量：{report.group_counts}")
    a(f"- 需人工复核的题目计分条目数：{report.needs_review_count}（自动简答题估分，禁止直接当作最终人工结论使用）")
    a("")

    a("## 分组学前/学后描述统计\n")
    a("| 组别 | n | 学前均值 | 学前标准差 | 学后均值 | 学后标准差 |")
    a("|---|---:|---:|---:|---:|---:|")
    for g in GROUPS:
        s = report.group_stats.get(g, {})
        if "warning" in s:
            a(f"| {g} | {s.get('n', 0)} | - | - | - | - |  <!-- {s['warning']} -->")
        else:
            a(f"| {g} | {s['n']} | {s['pre_mean']:.2f} | {s['pre_sd']:.2f} | {s['post_mean']:.2f} | {s['post_sd']:.2f} |")
    a("")

    a("## 增益分析\n")
    gs = report.gain_stats
    a(f"- 原始增益均值：{gs['raw_gain_mean']:.3f}" if gs["raw_gain_mean"] is not None else "- 原始增益均值：不可用")
    a(f"- 原始增益标准差：{gs['raw_gain_sd']:.3f}" if gs["raw_gain_sd"] is not None else "- 原始增益标准差：不可用（样本量<2）")
    a(f"- 标准化增益（Hake gain）均值：{gs['normalized_gain_mean']:.3f}" if gs["normalized_gain_mean"] is not None else "- 标准化增益均值：不可用")
    if gs["ceiling_effect_subjects"]:
        a(f"- 天花板效应（学前已满分，标准化增益未定义）被试：{gs['ceiling_effect_subjects']}")
    a(f"- Cohen's dz（配对效应量）：{gs['cohens_dz']:.3f}" if gs["cohens_dz"] is not None else "- Cohen's dz：不可用（样本量<2 或差值标准差为 0）")
    if report.between_group_d is not None:
        a(f"- Cohen's d（处理组 vs 对照组增益的组间效应量）：{report.between_group_d:.3f}")
    else:
        a("- Cohen's d（组间）：不可用（某一组样本量<2 或合并方差为 0）")
    a("")

    a("## 显著性检验\n")
    t = report.t_test
    a("### 配对 t 检验（标准库数值方法实现，适用条件：差值近似正态、独立同分布）")
    if t.p_value is not None:
        a(f"- n={t.n}，均值差={t.mean_diff:.3f}，标准差={t.sd_diff:.3f}，t({t.df})={t.t_stat:.3f}，双侧 p={t.p_value:.4f}")
        if t.ci_95:
            a(f"- 均值差 95% 置信区间：[{t.ci_95[0]:.3f}, {t.ci_95[1]:.3f}]")
        a(f"- 结论：{'差异在 α=0.05 水平下统计显著' if t.p_value < 0.05 else '差异未达到 α=0.05 的统计显著水平'}"
          "（注意：显著性仅反映样本证据强度，不直接等于效应大小或实际意义，请结合效应量解读）")
    else:
        a(f"- n={t.n}，无法计算有效的 t 统计量（样本过小或方差为 0），不作显著性判断。")
    if t.warnings:
        a("- ⚠ " + "；".join(t.warnings))
    a("")

    w = report.wilcoxon
    a("### Wilcoxon 符号秩检验（配对非参数检验，不依赖正态性假设）")
    a(f"- 方法：{'精确法（小样本枚举零假设分布）' if w.method == 'exact' else ('正态近似法（含连续性校正）' if w.method == 'normal_approx' else '不可用')}")
    if w.p_value is not None:
        a(f"- 有效样本 n={w.n_effective}（剔除差值为 0 的 {w.n_zero_dropped} 个），W+={w.w_plus:.1f}，W-={w.w_minus:.1f}，双侧 p={w.p_value:.4f}")
        a(f"- 结论：{'差异在 α=0.05 水平下统计显著' if w.p_value < 0.05 else '差异未达到 α=0.05 的统计显著水平'}")
    else:
        a("- 无法计算有效的 p 值（样本过小或方差退化）。")
    if w.warnings:
        a("- ⚠ " + "；".join(w.warnings))
    a("")

    if report.warnings:
        a("## 其他提示\n")
        for msg in report.warnings:
            a(f"- {msg}")
        a("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="通用推理能力学前/学后对照实验工具（无参数运行使用合成演示数据）")
    parser.add_argument("--seed", type=int, default=42, help="随机种子（分组与题序复现），默认 42")
    parser.add_argument("--n-subjects", type=int, default=20, help="演示数据被试人数，默认 20")
    parser.add_argument("--export-demo-csv", metavar="PATH", help="将内置演示数据的答卷导出为 CSV 后退出")
    parser.add_argument("--export-items-json", metavar="PATH", help="将内置演示题目蓝图导出为 JSON 后退出")
    parser.add_argument("--responses-csv", metavar="PATH", help="从 CSV 读取真实答卷（需配合 --items-json）")
    parser.add_argument("--items-json", metavar="PATH", help="从 JSON 读取题目蓝图（需配合 --responses-csv）")
    parser.add_argument("--out-csv", metavar="PATH", help="将判分汇总导出为 CSV")
    parser.add_argument("--multi-choice-scheme", choices=MULTI_CHOICE_SCHEMES, default="exact",
                         help="多选题判分方案，默认 exact（全对才给分）")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.export_demo_csv:
        _, _, _, _, responses = generate_demo_dataset(seed=args.seed, n_subjects=args.n_subjects)
        try:
            with open(args.export_demo_csv, "w", encoding="utf-8", newline="") as f:
                f.write(responses_to_csv_text(responses))
        except OSError as exc:
            print(f"[错误] 导出演示答卷 CSV 失败：{exc}", file=sys.stderr)
            return 2
        print(f"已导出演示答卷 CSV（{DEMO_DATA_DISCLAIMER}）：{args.export_demo_csv}")
        return 0

    if args.export_items_json:
        form_a, form_b = build_demo_blueprint()
        data = {"form_a": [item_to_dict(it) for it in form_a], "form_b": [item_to_dict(it) for it in form_b]}
        try:
            with open(args.export_items_json, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as exc:
            print(f"[错误] 导出题目蓝图 JSON 失败：{exc}", file=sys.stderr)
            return 2
        print(f"已导出题目蓝图 JSON：{args.export_items_json}")
        return 0

    is_demo = True
    if args.responses_csv or args.items_json:
        if not (args.responses_csv and args.items_json):
            print("[错误] --responses-csv 与 --items-json 必须同时提供。", file=sys.stderr)
            return 2
        try:
            with open(args.items_json, "r", encoding="utf-8") as f:
                items_data = json.load(f)
            form_a = [item_from_dict(d) for d in items_data["form_a"]]
            form_b = [item_from_dict(d) for d in items_data["form_b"]]
            with open(args.responses_csv, "r", encoding="utf-8") as f:
                responses = parse_responses_csv(f.read())
        except (OSError, ValueError, json.JSONDecodeError, KeyError) as exc:
            print(f"[错误] 读取输入数据失败：{exc}", file=sys.stderr)
            return 2

        for it in form_a + form_b:
            problems = it.validate()
            if problems:
                print(f"[错误] 题目蓝图校验失败：{problems}", file=sys.stderr)
                return 2

        known_ids = {it.item_id for it in form_a + form_b}
        subject_ids = sorted({r.subject_id for r in responses})
        validation = validate_responses(responses, known_ids, expected_subject_ids=set(subject_ids))
        if not validation.ok:
            print("[错误] 答卷数据校验失败：", file=sys.stderr)
            for p in validation.problems:
                print(f"  - {p}", file=sys.stderr)
            return 2
        groups = assign_groups(subject_ids, seed=args.seed)
        is_demo = False
    else:
        form_a, form_b, subject_ids, groups, responses = generate_demo_dataset(seed=args.seed, n_subjects=args.n_subjects)

    parallel_problems = validate_parallel_forms(form_a, form_b)
    if parallel_problems:
        print(f"[错误] 平行卷校验失败：{parallel_problems}", file=sys.stderr)
        return 2

    results, report = run_full_pipeline(form_a, form_b, subject_ids, groups, responses,
                                         multi_choice_scheme=args.multi_choice_scheme)

    print(render_chinese_report(report, is_demo=is_demo))

    if args.out_csv:
        summaries = [(tr, groups.get(sid, "unknown")) for (sid, phase), tr in results.items()]
        try:
            with open(args.out_csv, "w", encoding="utf-8", newline="") as f:
                f.write(summaries_to_csv_text(summaries))
        except OSError as exc:
            print(f"[错误] 导出判分汇总 CSV 失败：{exc}", file=sys.stderr)
            return 2
        print(f"\n判分汇总已导出：{args.out_csv}")

    return 0


if __name__ == "__main__":
    sys.exit(main())

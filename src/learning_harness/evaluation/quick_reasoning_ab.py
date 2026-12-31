#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
reasoning_ab_experiment.py
通用推理 A/B 对照实验 + 判分器。纯 Python 标准库实现，无第三方依赖，无真实 API 密钥。

功能：
  - A/B 两组配置（提示策略名、模型名占位、temperature、repeats）
  - 内置 >=12 道跨 arithmetic/logic/reading/code/commonsense 的题目和标准答案
  - 可插拔 respond_fn 接口 + 离线 mock 模型（baseline vs improved 可复现差异）
  - 判分器：文本规范化、数值容差、关键词/精确匹配、多选解析
  - 逐题记录正确性/耗时/置信度；汇总准确率、配对胜负、McNemar 检验、bootstrap 置信区间
  - 导出 JSON + CSV，打印对照表
  - --self-test 自检

运行：
  python3 reasoning_ab_experiment.py --self-test
  python3 reasoning_ab_experiment.py --repeats 5 --seed 42
"""
import argparse
import csv
import json
import math
import random
import re
import sys
import traceback
from typing import Any, Callable, Dict, List, Tuple

# ---------------------------------------------------------------------------
# 1. 题库（12 题，覆盖 5 大类）
# ---------------------------------------------------------------------------

QUESTIONS: List[Dict[str, Any]] = [
    {"id": "A1", "category": "arithmetic", "prompt": "17 + 25 = ?", "answer": "42", "type": "numeric", "tol": 0.0},
    {"id": "A2", "category": "arithmetic", "prompt": "12 * 8 = ?", "answer": "96", "type": "numeric", "tol": 0.0},
    {"id": "A3", "category": "arithmetic", "prompt": "144 / 12 = ?", "answer": "12", "type": "numeric", "tol": 0.01},
    {"id": "L1", "category": "logic", "prompt": "所有猫都是动物。Tom是一只猫。Tom是动物吗？(yes/no)", "answer": "yes", "type": "exact"},
    {"id": "L2", "category": "logic", "prompt": "如果下雨，地面会湿。现在地面没有湿。请问是否下雨了？(yes/no)", "answer": "no", "type": "exact"},
    {"id": "L3", "category": "logic", "prompt": "甲比乙高，乙比丙高，谁最矮？(甲/乙/丙)", "answer": "丙", "type": "exact"},
    {"id": "R1", "category": "reading", "prompt": "文章：小明周一去图书馆，周三去公园。问：小明周一去了哪里？", "answer": "图书馆", "type": "keyword"},
    {"id": "R2", "category": "reading", "prompt": "文章：会议原定周五，后改到周四。问：会议最终是哪天？", "answer": "周四", "type": "keyword"},
    {"id": "C1", "category": "code", "prompt": "Python中 print(2**3) 输出什么？", "answer": "8", "type": "numeric", "tol": 0.0},
    {"id": "C2", "category": "code", "prompt": "Python中 len('hello') 的值是？", "answer": "5", "type": "numeric", "tol": 0.0},
    {"id": "K1", "category": "commonsense", "prompt": "用来剪纸的工具是？ (A)锤子 (B)剪刀 (C)勺子", "answer": "B", "type": "mc",
     "choices": {"A": "锤子", "B": "剪刀", "C": "勺子"}},
    {"id": "K2", "category": "commonsense", "prompt": "太阳从哪个方向升起？", "answer": "东", "type": "keyword"},
]
assert len(QUESTIONS) >= 12, "题库必须至少12题"
_CATS = {q["category"] for q in QUESTIONS}
assert len(_CATS) >= 5, "题库必须覆盖至少5个类别"

# ---------------------------------------------------------------------------
# 2. 判分器：规范化 / 数值容差 / 关键词 / 精确匹配 / 多选解析
# ---------------------------------------------------------------------------

_YES_SYN = {"yes", "y", "true", "是", "对", "正确"}
_NO_SYN = {"no", "n", "false", "否", "不是", "错误"}


def normalize_text(s: Any) -> str:
    s = str(s).strip().lower()
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s


def _extract_number(text: str):
    m = re.findall(r"-?\d+\.?\d*", text)
    if not m:
        return None
    try:
        return float(m[0])
    except ValueError:
        return None


def grade(question: Dict[str, Any], response_text: str) -> bool:
    qtype = question["type"]
    norm_resp = normalize_text(response_text)
    if qtype == "numeric":
        got = _extract_number(str(response_text))
        if got is None:
            return False
        want = float(question["answer"])
        tol = float(question.get("tol", 1e-9))
        return abs(got - want) <= max(tol, 1e-9)
    if qtype == "exact":
        norm_ans = normalize_text(question["answer"])
        if norm_ans in _YES_SYN:
            return norm_resp in _YES_SYN
        if norm_ans in _NO_SYN:
            return norm_resp in _NO_SYN
        return norm_resp == norm_ans
    if qtype == "keyword":
        return normalize_text(question["answer"]) in norm_resp
    if qtype == "mc":
        m = re.search(r"\b([A-Da-d])\b", str(response_text))
        if m:
            return m.group(1).upper() == question["answer"].upper()
        for letter, text in question.get("choices", {}).items():
            if normalize_text(text) in norm_resp and letter.upper() == question["answer"].upper():
                return True
        return False
    raise ValueError(f"未知题型: {qtype}")


# ---------------------------------------------------------------------------
# 3. 可插拔 respond_fn 接口 + 离线 mock 模型
# ---------------------------------------------------------------------------
# respond_fn(question: dict, group: str, temperature: float, seed_key: str)
#   -> (response_text: str, elapsed_seconds: float, confidence: float)

def _correct_text(question: Dict[str, Any]) -> str:
    if question["type"] == "mc":
        return question["answer"]
    return str(question["answer"])


def _wrong_text(question: Dict[str, Any], rng: random.Random) -> str:
    if question["type"] == "numeric":
        delta = rng.choice([1, -1, 2, -2, 10, -10])
        return str(float(question["answer"]) + delta)
    if question["type"] == "mc":
        others = [k for k in question.get("choices", {}) if k != question["answer"]]
        return rng.choice(others) if others else "Z"
    if question["type"] == "exact":
        norm_ans = normalize_text(question["answer"])
        if norm_ans in _YES_SYN:
            return "no"
        if norm_ans in _NO_SYN:
            return "yes"
        return "不确定"
    return "不知道"


def mock_respond_fn(question: Dict[str, Any], group: str, temperature: float, seed_key: str) -> Tuple[str, float, float]:
    """离线 mock 模型：baseline(A) 与 improved(B) 有确定性可复现的准确率差异。"""
    rng = random.Random(f"{seed_key}|{group}|{question['id']}")
    base_p = {"A": 0.55, "B": 0.85}.get(group, 0.5)
    noise = rng.uniform(-0.05, 0.05)
    p_correct = base_p - temperature * 0.10 + noise
    p_correct = min(0.98, max(0.05, p_correct))
    is_correct = rng.random() < p_correct
    text = _correct_text(question) if is_correct else _wrong_text(question, rng)
    confidence = round(min(0.99, max(0.05, p_correct + rng.uniform(-0.1, 0.1))), 3)
    base_latency = 0.18 if group == "B" else 0.32
    elapsed = round(abs(rng.gauss(base_latency, 0.04)), 4)
    return text, elapsed, confidence


def load_respond_fn(module_path: str, func_name: str) -> Callable:
    """支持用户接入真实模型：--respond-fn-module pkg.mod --respond-fn-name func"""
    import importlib
    mod = importlib.import_module(module_path)
    fn = getattr(mod, func_name)
    return fn


# ---------------------------------------------------------------------------
# 4. 实验执行
# ---------------------------------------------------------------------------

def run_experiment(seed: int, repeats: int, temp_a: float, temp_b: float,
                    respond_fn: Callable) -> List[Dict[str, Any]]:
    records = []
    for rep in range(repeats):
        seed_key = f"{seed}-{rep}"
        for q in QUESTIONS:
            for group, temp in (("A", temp_a), ("B", temp_b)):
                try:
                    text, elapsed, conf = respond_fn(q, group, temp, seed_key)
                except Exception as e:  # noqa: BLE001
                    text, elapsed, conf = f"__ERROR__:{e}", 0.0, 0.0
                try:
                    correct = grade(q, text)
                except Exception:
                    correct = False
                records.append({
                    "repeat": rep, "question_id": q["id"], "category": q["category"],
                    "group": group, "temperature": temp, "response": text,
                    "correct": correct, "elapsed_s": elapsed, "confidence": conf,
                })
    return records


# ---------------------------------------------------------------------------
# 5. 统计检验：配对胜负 / McNemar / bootstrap CI
# ---------------------------------------------------------------------------

def paired_arrays(records: List[Dict[str, Any]]) -> Tuple[List[bool], List[bool]]:
    by_key: Dict[Tuple[int, str], Dict[str, bool]] = {}
    for r in records:
        key = (r["repeat"], r["question_id"])
        by_key.setdefault(key, {})[r["group"]] = r["correct"]
    a_arr, b_arr = [], []
    for key in sorted(by_key.keys()):
        pair = by_key[key]
        if "A" in pair and "B" in pair:
            a_arr.append(pair["A"])
            b_arr.append(pair["B"])
    return a_arr, b_arr


def mcnemar_test(a_arr: List[bool], b_arr: List[bool]) -> Dict[str, Any]:
    n10 = sum(1 for a, b in zip(a_arr, b_arr) if a and not b)   # A对 B错
    n01 = sum(1 for a, b in zip(a_arr, b_arr) if (not a) and b)  # A错 B对
    n = n10 + n01
    if n == 0:
        p_value = 1.0
    else:
        k = min(n10, n01)
        tail = sum(math.comb(n, i) for i in range(0, k + 1)) * (0.5 ** n)
        p_value = min(1.0, 2.0 * tail)
    return {"n10_A_right_B_wrong": n10, "n01_A_wrong_B_right": n01, "n_discordant": n, "p_value": round(p_value, 6)}


def bootstrap_ci_diff(a_arr: List[bool], b_arr: List[bool], seed: int, n_boot: int = 1000) -> Dict[str, float]:
    n = len(a_arr)
    if n == 0:
        return {"diff_mean": 0.0, "ci_low": 0.0, "ci_high": 0.0}
    rng = random.Random(seed)
    diffs = []
    for _ in range(n_boot):
        idx = [rng.randrange(n) for _ in range(n)]
        a_mean = sum(1 for i in idx if a_arr[i]) / n
        b_mean = sum(1 for i in idx if b_arr[i]) / n
        diffs.append(b_mean - a_mean)
    diffs.sort()
    lo = diffs[int(0.025 * n_boot)]
    hi = diffs[min(n_boot - 1, int(0.975 * n_boot))]
    return {"diff_mean": round(sum(diffs) / n_boot, 4), "ci_low": round(lo, 4), "ci_high": round(hi, 4)}


def summarize(records: List[Dict[str, Any]], seed: int) -> Dict[str, Any]:
    groups = {"A": [r for r in records if r["group"] == "A"],
              "B": [r for r in records if r["group"] == "B"]}
    acc = {g: (sum(1 for r in rs if r["correct"]) / len(rs) if rs else 0.0) for g, rs in groups.items()}

    per_cat: Dict[str, Dict[str, float]] = {}
    for cat in sorted(_CATS):
        row = {}
        for g in ("A", "B"):
            sub = [r for r in groups[g] if r["category"] == cat]
            row[g] = round(sum(1 for r in sub if r["correct"]) / len(sub), 4) if sub else 0.0
        per_cat[cat] = row

    a_arr, b_arr = paired_arrays(records)
    a_win = sum(1 for a, b in zip(a_arr, b_arr) if a and not b)
    b_win = sum(1 for a, b in zip(a_arr, b_arr) if b and not a)
    tie = len(a_arr) - a_win - b_win

    mcnemar = mcnemar_test(a_arr, b_arr)
    boot = bootstrap_ci_diff(a_arr, b_arr, seed)

    return {
        "n_records": len(records), "n_paired": len(a_arr),
        "accuracy": {"A": round(acc["A"], 4), "B": round(acc["B"], 4)},
        "accuracy_by_category": per_cat,
        "paired_win_loss": {"A_wins": a_win, "B_wins": b_win, "ties": tie},
        "mcnemar": mcnemar,
        "bootstrap_ci_diff_B_minus_A": boot,
    }


def print_comparison_table(summary: Dict[str, Any]) -> None:
    print("=" * 60)
    print(f"{'类别':<14}{'A准确率':>12}{'B准确率':>12}")
    for cat, row in summary["accuracy_by_category"].items():
        print(f"{cat:<14}{row['A']:>12.2%}{row['B']:>12.2%}")
    print("-" * 60)
    print(f"{'总体':<14}{summary['accuracy']['A']:>12.2%}{summary['accuracy']['B']:>12.2%}")
    print("=" * 60)
    wl = summary["paired_win_loss"]
    print(f"配对胜负: A胜={wl['A_wins']} B胜={wl['B_wins']} 平局={wl['ties']}")
    mc = summary["mcnemar"]
    print(f"McNemar检验: n10={mc['n10_A_right_B_wrong']} n01={mc['n01_A_wrong_B_right']} p值={mc['p_value']}")
    bt = summary["bootstrap_ci_diff_B_minus_A"]
    print(f"Bootstrap 95% CI (B-A准确率差): mean={bt['diff_mean']} CI=[{bt['ci_low']}, {bt['ci_high']}]")


# ---------------------------------------------------------------------------
# 6. 导出
# ---------------------------------------------------------------------------

def export_json(path: str, records: List[Dict[str, Any]], summary: Dict[str, Any]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"records": records, "summary": summary}, f, ensure_ascii=False, indent=2)


def export_csv(path: str, records: List[Dict[str, Any]]) -> None:
    if not records:
        return
    fields = list(records[0].keys())
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in records:
            writer.writerow(r)


# ---------------------------------------------------------------------------
# 7. 自检
# ---------------------------------------------------------------------------

def self_test() -> None:
    assert len(QUESTIONS) >= 12
    assert grade({"type": "numeric", "answer": "42", "tol": 0.0}, "the answer is 42") is True
    assert grade({"type": "numeric", "answer": "42", "tol": 0.0}, "41") is False
    assert grade({"type": "exact", "answer": "yes"}, "Yes") is True
    assert grade({"type": "exact", "answer": "no"}, "是") is False
    assert grade({"type": "keyword", "answer": "图书馆"}, "他去了图书馆看书") is True
    assert grade({"type": "mc", "answer": "B", "choices": {"A": "x", "B": "y"}}, "I think (B) is right") is True

    records = run_experiment(seed=42, repeats=5, temp_a=0.7, temp_b=0.3, respond_fn=mock_respond_fn)
    assert len(records) == 5 * len(QUESTIONS) * 2
    summary = summarize(records, seed=42)
    assert 0.0 <= summary["accuracy"]["A"] <= 1.0
    assert 0.0 <= summary["accuracy"]["B"] <= 1.0
    assert summary["accuracy"]["B"] >= summary["accuracy"]["A"] - 0.4  # improved 通常不差
    assert 0.0 <= summary["mcnemar"]["p_value"] <= 1.0
    ci = summary["bootstrap_ci_diff_B_minus_A"]
    assert ci["ci_low"] <= ci["ci_high"]

    records2 = run_experiment(seed=42, repeats=5, temp_a=0.7, temp_b=0.3, respond_fn=mock_respond_fn)
    assert records == records2, "同种子必须可复现"

    import os
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        jp = os.path.join(td, "out.json")
        cp = os.path.join(td, "out.csv")
        export_json(jp, records, summary)
        export_csv(cp, records)
        assert os.path.getsize(jp) > 0
        assert os.path.getsize(cp) > 0

    print("PASS reasoning_ab_experiment self-test: "
          f"accA={summary['accuracy']['A']:.2%} accB={summary['accuracy']['B']:.2%} "
          f"mcnemar_p={summary['mcnemar']['p_value']}")


# ---------------------------------------------------------------------------
# 8. CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="推理 A/B 对照实验 + 判分器")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--temp-a", type=float, default=0.7, dest="temp_a")
    parser.add_argument("--temp-b", type=float, default=0.3, dest="temp_b")
    parser.add_argument("--model-a", type=str, default="baseline-mock")
    parser.add_argument("--model-b", type=str, default="improved-mock")
    parser.add_argument("--respond-fn-module", type=str, default="")
    parser.add_argument("--respond-fn-name", type=str, default="mock_respond_fn")
    parser.add_argument("--out-json", type=str, default="ab_results.json")
    parser.add_argument("--out-csv", type=str, default="ab_results.csv")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            self_test()
            return 0

        if args.respond_fn_module:
            respond_fn = load_respond_fn(args.respond_fn_module, args.respond_fn_name)
        else:
            respond_fn = mock_respond_fn

        random.seed(args.seed)
        records = run_experiment(args.seed, args.repeats, args.temp_a, args.temp_b, respond_fn)
        summary = summarize(records, args.seed)
        summary["config"] = {"model_a": args.model_a, "model_b": args.model_b,
                              "temp_a": args.temp_a, "temp_b": args.temp_b,
                              "repeats": args.repeats, "seed": args.seed}
        print_comparison_table(summary)
        export_json(args.out_json, records, summary)
        export_csv(args.out_csv, records)
        print(f"已导出: {args.out_json}, {args.out_csv}")
        return 0
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())

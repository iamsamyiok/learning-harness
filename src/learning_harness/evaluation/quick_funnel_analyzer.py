#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
funnel_log_analyzer.py
漏斗日志分析脚本（纯标准库）。读取 JSONL/CSV 埋点日志，按用户去重构建有序漏斗，
计算每步人数/转化率/流失/中位耗时，支持按日期/渠道/版本分组，输出终端表+JSON+CSV，
并给出自动洞察（最大流失步骤、异常分组）。容忍缺字段/坏行并计数。

日志字段：timestamp, user_id, session_id, event, step, properties(JSON字符串或dict)
  - step 缺失时回退使用 event 字段作为漏斗步骤名。

运行：
  python3 funnel_log_analyzer.py --self-test
  python3 funnel_log_analyzer.py --demo --out-json report.json --out-csv steps.csv
  python3 funnel_log_analyzer.py --input logs.jsonl --steps impression,click,signup,activate,pay
"""
import argparse
import csv
import json
import random
import statistics
import sys
import traceback
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_STEPS = ["impression", "click", "signup", "activate", "pay"]
STEP_DISPLAY = {"impression": "曝光", "click": "点击", "signup": "注册",
                "activate": "激活", "pay": "付费"}

# ---------------------------------------------------------------------------
# 1. 日志解析（容忍缺字段/坏行）
# ---------------------------------------------------------------------------


def _parse_timestamp(raw: Any) -> datetime:
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


def _parse_properties(raw: Any) -> Dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def normalize_record(raw: Dict[str, Any]) -> Dict[str, Any]:
    """将原始行规范化为内部记录；缺少必需字段时抛 ValueError（由调用方计入坏行）。"""
    user_id = raw.get("user_id")
    ts_raw = raw.get("timestamp")
    step = raw.get("step") or raw.get("event")
    if not user_id or not ts_raw or not step:
        raise ValueError("缺少必需字段 user_id/timestamp/step(event)")
    timestamp = _parse_timestamp(ts_raw)
    session_id = raw.get("session_id") or f"{user_id}_default_session"
    properties = _parse_properties(raw.get("properties"))
    return {"user_id": str(user_id), "session_id": str(session_id), "step": str(step),
            "timestamp": timestamp, "properties": properties}


def load_jsonl(path: str) -> Tuple[List[Dict[str, Any]], int]:
    records, bad = [], 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
                records.append(normalize_record(raw))
            except (json.JSONDecodeError, ValueError, TypeError):
                bad += 1
    return records, bad


def load_csv(path: str) -> Tuple[List[Dict[str, Any]], int]:
    records, bad = [], 0
    with open(path, "r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                records.append(normalize_record(row))
            except (ValueError, TypeError):
                bad += 1
    return records, bad


def load_logs(path: str, fmt: str = "auto") -> Tuple[List[Dict[str, Any]], int]:
    if fmt == "auto":
        fmt = "csv" if path.lower().endswith(".csv") else "jsonl"
    if fmt == "csv":
        return load_csv(path)
    return load_jsonl(path)


# ---------------------------------------------------------------------------
# 2. 演示日志生成 (--demo)
# ---------------------------------------------------------------------------

_CHANNELS = ["organic", "ads", "referral", "social"]
_VERSIONS = ["v1", "v2"]
_CHANNEL_PENALTY = {"organic": 1.0, "ads": 0.55, "referral": 0.9, "social": 0.75}


def generate_demo_lines(n_users: int = 600, seed: int = 42, steps: Optional[List[str]] = None) -> List[str]:
    """生成演示 JSONL 行（含少量重复事件/乱序时间戳/异常坏行，用于测试健壮性）。"""
    steps = steps or DEFAULT_STEPS
    rng = random.Random(seed)
    base_probs = [1.0, 0.45, 0.50, 0.60, 0.35][: len(steps)]
    while len(base_probs) < len(steps):
        base_probs.append(0.5)
    base_date = datetime(2026, 1, 1)
    lines: List[str] = []
    for u in range(n_users):
        user_id = f"u{u:05d}"
        channel = rng.choice(_CHANNELS)
        version = rng.choice(_VERSIONS)
        entry_date = base_date + timedelta(days=rng.randrange(10))
        t = entry_date + timedelta(hours=rng.randrange(24))
        penalty = _CHANNEL_PENALTY[channel]
        for i, step in enumerate(steps):
            p = min(0.98, base_probs[i] * (penalty if i > 0 else 1.0))
            if i > 0:
                if rng.random() >= p:
                    break
                t = t + timedelta(minutes=rng.randint(1, 240))
            session_id = f"{user_id}_s{rng.randint(0,1)}"
            props = {"channel": channel, "version": version}
            lines.append(json.dumps({"timestamp": t.isoformat(), "user_id": user_id,
                                      "session_id": session_id, "event": step, "step": step,
                                      "properties": props}, ensure_ascii=False))
            if rng.random() < 0.04:  # 重复事件
                dup_t = t + timedelta(minutes=rng.randint(1, 5))
                lines.append(json.dumps({"timestamp": dup_t.isoformat(), "user_id": user_id,
                                          "session_id": session_id, "event": step, "step": step,
                                          "properties": props}, ensure_ascii=False))
            if rng.random() < 0.02:  # 乱序异常时间戳（比上一条还早）
                bad_t = t - timedelta(hours=rng.randint(1, 5))
                lines.append(json.dumps({"timestamp": bad_t.isoformat(), "user_id": user_id,
                                          "session_id": session_id, "event": step, "step": step,
                                          "properties": props}, ensure_ascii=False))
    # 注入少量坏行用于测试容错
    n_bad = max(3, n_users // 100)
    for _ in range(n_bad):
        choice = rng.randint(0, 2)
        if choice == 0:
            lines.append("{not a valid json line")
        elif choice == 1:
            lines.append(json.dumps({"user_id": "uXXXXX", "event": "click"}))  # 缺 timestamp
        else:
            lines.append(json.dumps({"timestamp": "not-a-timestamp", "user_id": "uYYYYY", "event": "click"}))
    rng.shuffle(lines)
    return lines


def write_demo_file(path: str, n_users: int = 600, seed: int = 42, steps: Optional[List[str]] = None) -> None:
    lines = generate_demo_lines(n_users=n_users, seed=seed, steps=steps)
    with open(path, "w", encoding="utf-8") as f:
        for line in lines:
            f.write(line + "\n")


# ---------------------------------------------------------------------------
# 3. 构建漏斗（按用户去重，顺序、去重、异常处理）
# ---------------------------------------------------------------------------

def _group_by_user(records: List[Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    by_user: Dict[str, List[Dict[str, Any]]] = {}
    for r in records:
        by_user.setdefault(r["user_id"], []).append(r)
    for u in by_user:
        by_user[u].sort(key=lambda r: r["timestamp"])
    return by_user


def compute_user_progress(user_events: List[Dict[str, Any]], steps: List[str]) -> Dict[str, Any]:
    reached: Dict[str, datetime] = {}
    cursor: Optional[datetime] = None
    duplicate_count = 0
    anomaly_count = 0
    for step in steps:
        candidates = [e["timestamp"] for e in user_events if e["step"] == step
                      and (cursor is None or e["timestamp"] >= cursor)]
        all_of_step = [e["timestamp"] for e in user_events if e["step"] == step]
        if candidates:
            t0 = min(candidates)
            reached[step] = t0
            cursor = t0
            duplicate_count += max(0, len(candidates) - 1)
            anomaly_count += max(0, len(all_of_step) - len(candidates))
            # 不满足顺序约束但存在该步骤事件，说明存在乱序异常
            if len(all_of_step) > len(candidates):
                pass
        else:
            if all_of_step:
                anomaly_count += len(all_of_step)
            break
    entry_props: Dict[str, Any] = user_events[0]["properties"] if user_events else {}
    entry_date = user_events[0]["timestamp"].date().isoformat() if user_events else None
    return {"reached": reached, "duplicate_count": duplicate_count, "anomaly_count": anomaly_count,
            "channel": entry_props.get("channel"), "version": entry_props.get("version"),
            "entry_date": entry_date}


def build_funnel(records: List[Dict[str, Any]], steps: List[str]) -> Dict[str, Any]:
    by_user = _group_by_user(records)
    progresses = {u: compute_user_progress(evs, steps) for u, evs in by_user.items()}

    counts = {s: 0 for s in steps}
    durations: Dict[str, List[float]] = {s: [] for s in steps[1:]}
    total_dup = 0
    total_anomaly = 0
    for u, prog in progresses.items():
        reached = prog["reached"]
        for s in steps:
            if s in reached:
                counts[s] += 1
        for i in range(1, len(steps)):
            prev, cur = steps[i - 1], steps[i]
            if prev in reached and cur in reached:
                durations[cur].append((reached[cur] - reached[prev]).total_seconds())
        total_dup += prog["duplicate_count"]
        total_anomaly += prog["anomaly_count"]

    step_rows = []
    for i, s in enumerate(steps):
        prev_count = counts[steps[i - 1]] if i > 0 else None
        conv_from_prev = round(counts[s] / prev_count, 4) if prev_count else (1.0 if i == 0 else None)
        dropoff = (prev_count - counts[s]) if prev_count is not None else 0
        med_dur = round(statistics.median(durations[s]), 2) if i > 0 and durations[s] else None
        step_rows.append({
            "step": s, "display": STEP_DISPLAY.get(s, s), "count": counts[s],
            "conversion_from_prev": conv_from_prev, "dropoff_from_prev": dropoff,
            "median_duration_seconds": med_dur,
        })
    total_conversion = round(counts[steps[-1]] / counts[steps[0]], 4) if counts[steps[0]] else 0.0

    return {
        "n_users": len(progresses), "steps": steps, "step_rows": step_rows,
        "total_conversion": total_conversion,
        "duplicate_event_count": total_dup, "anomaly_event_count": total_anomaly,
        "progresses": progresses,
    }


# ---------------------------------------------------------------------------
# 4. 分组分析与自动洞察
# ---------------------------------------------------------------------------

def group_breakdown(funnel: Dict[str, Any], steps: List[str], group_key: str) -> Dict[str, Dict[str, Any]]:
    progresses = funnel["progresses"]
    groups: Dict[str, List[str]] = {}
    for u, prog in progresses.items():
        key = prog.get(group_key) if group_key != "entry_date" else prog.get("entry_date")
        key = key if key else "unknown"
        groups.setdefault(str(key), []).append(u)

    result = {}
    for key, users in groups.items():
        counts = {s: 0 for s in steps}
        for u in users:
            reached = progresses[u]["reached"]
            for s in steps:
                if s in reached:
                    counts[s] += 1
        total_conv = round(counts[steps[-1]] / counts[steps[0]], 4) if counts[steps[0]] else 0.0
        result[key] = {"n_users": len(users), "counts": counts, "total_conversion": total_conv}
    return result


def find_anomalous_groups(breakdown: Dict[str, Dict[str, Any]], min_n: int = 5) -> List[Dict[str, Any]]:
    eligible = {k: v for k, v in breakdown.items() if v["n_users"] >= min_n}
    if len(eligible) < 2:
        return []
    convs = [v["total_conversion"] for v in eligible.values()]
    mean = statistics.mean(convs)
    stdev = statistics.pstdev(convs) if len(convs) > 1 else 0.0
    anomalies = []
    for key, v in eligible.items():
        if stdev > 0 and v["total_conversion"] < mean - stdev:
            anomalies.append({"group": key, "total_conversion": v["total_conversion"],
                               "n_users": v["n_users"], "mean_conversion": round(mean, 4)})
    return sorted(anomalies, key=lambda x: x["total_conversion"])


def biggest_dropoff_step(step_rows: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    candidates = [r for r in step_rows if r["conversion_from_prev"] is not None and r["dropoff_from_prev"] is not None
                  and r["dropoff_from_prev"] > 0]
    if not candidates:
        return None
    return min(candidates, key=lambda r: r["conversion_from_prev"])


# ---------------------------------------------------------------------------
# 5. 输出
# ---------------------------------------------------------------------------

def print_funnel_table(funnel: Dict[str, Any]) -> None:
    print("=" * 66)
    print(f"{'步骤':<12}{'人数':>8}{'环比转化':>12}{'流失人数':>10}{'中位耗时(秒)':>16}")
    for row in funnel["step_rows"]:
        conv = f"{row['conversion_from_prev']:.2%}" if row["conversion_from_prev"] is not None else "N/A"
        dur = f"{row['median_duration_seconds']}" if row["median_duration_seconds"] is not None else "N/A"
        print(f"{row['display']:<12}{row['count']:>8}{conv:>12}{row['dropoff_from_prev']:>10}{dur:>16}")
    print("-" * 66)
    print(f"总体转化率: {funnel['total_conversion']:.2%}   去重用户数: {funnel['n_users']}   "
          f"重复事件数: {funnel['duplicate_event_count']}   异常事件数: {funnel['anomaly_event_count']}")
    print("=" * 66)


def export_json(path: str, payload: Dict[str, Any]) -> None:
    def _default(o):
        return str(o)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2, default=_default)


def export_csv(path: str, step_rows: List[Dict[str, Any]]) -> None:
    fields = ["step", "display", "count", "conversion_from_prev", "dropoff_from_prev", "median_duration_seconds"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in step_rows:
            writer.writerow({k: row[k] for k in fields})


# ---------------------------------------------------------------------------
# 6. 自检
# ---------------------------------------------------------------------------

def self_test() -> None:
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        demo_path = os.path.join(td, "demo.jsonl")
        write_demo_file(demo_path, n_users=300, seed=7)
        records, bad = load_logs(demo_path, fmt="jsonl")
        assert bad >= 3, "应当检测到注入的坏行"
        assert len(records) > 0

        funnel = build_funnel(records, DEFAULT_STEPS)
        assert funnel["n_users"] <= 300
        counts = [row["count"] for row in funnel["step_rows"]]
        assert counts == sorted(counts, reverse=True), "漏斗人数必须逐步非递增"
        assert 0.0 <= funnel["total_conversion"] <= 1.0
        assert funnel["duplicate_event_count"] >= 0
        assert funnel["anomaly_event_count"] >= 0

        bstep = biggest_dropoff_step(funnel["step_rows"])
        assert bstep is not None and bstep["step"] in DEFAULT_STEPS

        channel_bd = group_breakdown(funnel, DEFAULT_STEPS, "channel")
        assert set(channel_bd.keys()) <= set(_CHANNELS) | {"unknown"}
        anomalies = find_anomalous_groups(channel_bd, min_n=3)
        assert isinstance(anomalies, list)

        date_bd = group_breakdown(funnel, DEFAULT_STEPS, "entry_date")
        assert len(date_bd) >= 1

        jp = os.path.join(td, "report.json")
        cp = os.path.join(td, "steps.csv")
        export_json(jp, {"funnel": {k: v for k, v in funnel.items() if k != "progresses"},
                          "channel_breakdown": channel_bd, "bad_lines": bad})
        export_csv(cp, funnel["step_rows"])
        assert os.path.getsize(jp) > 0 and os.path.getsize(cp) > 0

        # CSV 格式读取健壮性测试
        csv_path = os.path.join(td, "demo.csv")
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["timestamp", "user_id", "session_id", "event", "step", "properties"])
            w.writerow(["2026-01-01T00:00:00", "u1", "s1", "impression", "impression",
                        json.dumps({"channel": "ads"})])
            w.writerow(["", "u2", "s1", "click", "click", "{}"])  # 缺 timestamp -> 坏行
            w.writerow(["2026-01-01T00:05:00", "u1", "s1", "click", "click",
                        json.dumps({"channel": "ads"})])
        recs_csv, bad_csv = load_csv(csv_path)
        assert bad_csv == 1
        assert len(recs_csv) == 2

    print(f"PASS funnel_log_analyzer self-test: n_users={funnel['n_users']} "
          f"total_conversion={funnel['total_conversion']:.2%} bad_lines={bad} "
          f"biggest_dropoff={bstep['step']}")


# ---------------------------------------------------------------------------
# 7. CLI
# ---------------------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="漏斗日志分析脚本")
    parser.add_argument("--input", type=str, default="")
    parser.add_argument("--format", type=str, default="auto", choices=["auto", "csv", "jsonl"])
    parser.add_argument("--steps", type=str, default=",".join(DEFAULT_STEPS))
    parser.add_argument("--group-by", type=str, default="entry_date,channel,version")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--demo-users", type=int, default=600)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out-json", type=str, default="funnel_report.json")
    parser.add_argument("--out-csv", type=str, default="funnel_steps.csv")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    try:
        if args.self_test:
            self_test()
            return 0

        steps = [s.strip() for s in args.steps.split(",") if s.strip()]
        if not steps:
            raise ValueError("--steps 不能为空")

        if args.demo or not args.input:
            import os
            import tempfile
            demo_path = os.path.join(tempfile.gettempdir(), f"funnel_demo_{args.seed}.jsonl")
            write_demo_file(demo_path, n_users=args.demo_users, seed=args.seed, steps=steps)
            records, bad = load_logs(demo_path, fmt="jsonl")
            print(f"[demo] 已生成演示日志: {demo_path}")
        else:
            records, bad = load_logs(args.input, fmt=args.format)

        print(f"读取日志: 有效记录={len(records)}  坏行(已跳过)={bad}")
        funnel = build_funnel(records, steps)
        print_funnel_table(funnel)

        group_keys = [g.strip() for g in args.group_by.split(",") if g.strip()]
        breakdowns = {g: group_breakdown(funnel, steps, g) for g in group_keys}
        all_anomalies = []
        for g, bd in breakdowns.items():
            for a in find_anomalous_groups(bd):
                a["group_by"] = g
                all_anomalies.append(a)

        bstep = biggest_dropoff_step(funnel["step_rows"])
        print("-" * 66)
        if bstep:
            print(f"洞察-最大流失步骤: {bstep['display']}（转化率 {bstep['conversion_from_prev']:.2%}，"
                  f"流失 {bstep['dropoff_from_prev']} 人）")
        if all_anomalies:
            print("洞察-异常分组:")
            for a in all_anomalies[:5]:
                print(f"  [{a['group_by']}={a['group']}] 转化率={a['total_conversion']:.2%} "
                      f"(整体均值={a['mean_conversion']:.2%}, n={a['n_users']})")
        else:
            print("洞察-异常分组: 未发现显著异常分组")
        print("=" * 66)

        payload = {
            "funnel": {k: v for k, v in funnel.items() if k != "progresses"},
            "bad_lines": bad,
            "breakdowns": breakdowns,
            "insights": {"biggest_dropoff_step": bstep, "anomalous_groups": all_anomalies},
        }
        export_json(args.out_json, payload)
        export_csv(args.out_csv, funnel["step_rows"])
        print(f"已导出: {args.out_json}, {args.out_csv}")
        return 0
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())

# -*- coding: utf-8 -*-
"""unattended — 无人值守五项硬门(2026-12-31 复杂实测翻车后补)。

实测教训: lh 第一轮覆盖原 expenses.csv 自造数据、回复数字与
report.txt 不一致, 靠验收门+人工复验才拦下。无人值守合格补五项,
全自动无人工确认:
 1 数据保护硬门: 运行前对工作区数据文件(.csv/.tsv/.json/.db 等)
   哈希快照, 运行后比对; 未被目标明确要求修改的数据文件被改/删
   → 违规, 判定 unverified(fail-closed)。
 2 回复数字一致性: 回复中的大额/带小数/千分位数字须能在产物或
   目标中找到; 找不到 → 编数字嫌疑, unverified。
 3 token 预算硬上限: 绝对天花板 400k, 配置配再大也不越
   (adaptive_budget 的 CAPS 不再被配置放大)。
 4 验收全覆盖: 无 acceptance 的 done 任务 outcome 恒 unverified
   (既有行为), 且 unattended 报告明示 coverage 缺口。
 5 失败自动返工上限: repair 最多 N 次(默认 2), 超限人话报告
   REPAIR_EXHAUSTED, 不冒充成功、不无限重试烧额度。
纯函数为主, 可单测; run_service 只接线不改判定口径之外逻辑。
"""
from __future__ import annotations

import hashlib
import os
import re

DATA_EXTS = {".csv", ".tsv", ".json", ".jsonl", ".db", ".sqlite",
             ".xlsx", ".parquet"}
TOKEN_HARD_CEILING = 400_000
MAX_REPAIR_ATTEMPTS = 2
_MODIFY_WORDS = ("修改", "更新", "改写", "覆盖", "删除", "写入", "保存到",
                 "update", "modify", "overwrite", "delete", "write to")


def snapshot_data_files(workspace: str, max_files: int = 500,
                        max_bytes: int = 8 * 1024 * 1024) -> dict:
    """工作区数据文件 relpath->sha256 快照(跳过隐藏目录/大文件)。"""
    out: dict[str, str] = {}
    if not workspace or not os.path.isdir(workspace):
        return out
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if not d.startswith(".")
                   and d != "__pycache__"]
        for name in files:
            if os.path.splitext(name)[1].lower() not in DATA_EXTS:
                continue
            fp = os.path.join(root, name)
            try:
                if os.path.getsize(fp) > max_bytes:
                    continue
                h = hashlib.sha256()
                with open(fp, "rb") as f:
                    for chunk in iter(lambda: f.read(65536), b""):
                        h.update(chunk)
            except OSError:
                continue
            out[os.path.relpath(fp, workspace)] = h.hexdigest()
            if len(out) >= max_files:
                return out
    return out


def check_data_protection(before: dict, after: dict,
                          goal: str = "") -> list[dict]:
    """既有数据文件被改/删且目标未明确要求 → 违规清单。"""
    violations = []
    g = goal or ""
    for rel, digest in (before or {}).items():
        base = os.path.basename(rel)
        explicitly = base in g and any(w in g for w in _MODIFY_WORDS)
        if explicitly:
            continue
        if rel not in (after or {}):
            violations.append({"file": rel, "kind": "deleted"})
        elif after[rel] != digest:
            violations.append({"file": rel, "kind": "modified"})
    return violations


_NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}\b|\d{5,}(?:\.\d+)?")


def _norm_num(s: str) -> str:
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        return s
    return f"{v:.2f}".rstrip("0").rstrip(".") if "." in s else str(int(v))


def check_reply_numbers(reply: str, artifact_texts: list[str],
                        goal: str = "") -> list[str]:
    """回复大额/金额数字须在产物或目标中出现, 否则编数字嫌疑。"""
    if not reply or not artifact_texts:
        return []
    hay = "\n".join(artifact_texts) + "\n" + (goal or "")
    hay_norm = {_norm_num(m) for m in _NUM.findall(hay)}
    hay_raw = hay.replace(",", "")
    bad = []
    for m in _NUM.findall(reply):
        if _norm_num(m) in hay_norm or m.replace(",", "") in hay_raw:
            continue
        if m not in bad:
            bad.append(m)
    return bad


def clamp_token_budget(requested: int) -> int:
    """token 硬上限: 0(不限)也钳到天花板, 无人值守不许无限烧。"""
    if not requested or requested <= 0:
        return TOKEN_HARD_CEILING
    return min(int(requested), TOKEN_HARD_CEILING)


def acceptance_coverage(acceptance: dict | None) -> dict:
    checks = len(acceptance or {})
    return {"checks": checks, "covered": checks > 0,
            "gap": "" if checks else "no_acceptance_unverified_by_design"}


def repair_decision(attempts_done: int,
                    max_attempts: int = MAX_REPAIR_ATTEMPTS) -> dict:
    if attempts_done < max_attempts:
        return {"action": "retry", "attempt": attempts_done + 1,
                "max_attempts": max_attempts}
    return {"action": "exhausted", "flag": "REPAIR_EXHAUSTED",
            "message": f"自动返工已达上限 {max_attempts} 次, "
                       "未通过验收, 不冒充成功; 请人工查看产物与失败项。",
            "max_attempts": max_attempts}


def collect_number_check_texts(workspace: str, artifacts,
                               acceptance: dict | None = None,
                               max_bytes: int = 262144) -> list[str]:
    """数字一致性比对文本: 产物 + 验收标准引用的文件。

    shell 生成的产物(如 main.py 写出的 report.txt)不在 artifacts
    (只记 write_file)里, 只比 artifacts 会把报表里真实存在的数字
    误判成编数字(2026-12-31 954 实测: 5,000.00 在 report.txt 里
    却被降 unverified 并连带回滚注入记忆)。验收引用的文件是派活方
    指定的确定性产物, 必须纳入比对。路径越界/缺失/过大跳过。
    """
    paths: list[str] = []
    for art in artifacts or []:
        if isinstance(art, str) and art and art not in paths:
            paths.append(art)
    for spec in (acceptance or {}).values():
        if isinstance(spec, dict):
            p = spec.get("path")
            if isinstance(p, str) and p and p not in paths:
                paths.append(p)
    texts: list[str] = []
    if not workspace:
        return texts
    root = os.path.realpath(workspace)
    for rel in paths:
        fp = os.path.realpath(os.path.join(root, rel))
        if os.path.commonpath([root, fp]) != root:
            continue
        try:
            if os.path.isfile(fp) and os.path.getsize(fp) < max_bytes:
                with open(fp, encoding="utf-8", errors="ignore") as f:
                    texts.append(f.read())
        except OSError:
            continue
    return texts

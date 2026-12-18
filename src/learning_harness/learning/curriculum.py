# -*- coding: utf-8 -*-
"""curriculum — 自动课程探索的最小闭环(Voyager 式自动课程的本地版)。

从失败模式(被合同拒绝的候选、回归记忆、失败运行)生成带确定性验收的
练习任务集, 供 benchmark 配对实验或日常练习使用。生成是确定性的纯函数:
同样的失败输入恒得同样的课程; 任务只在隔离工作区写练习文件, 不触碰
用户真实文件。课程任务本身不证明学习收益, 收益仍由配对 benchmark 判定。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

# 失败信号 → 练习模板(goal, acceptance, seed_files)
_TEMPLATES = [
    (("file", "文件", "目录", "directory", "write"),
     "在工作区创建 practice/notes.md, 内容恰好一行 'practice ok', 然后读出来确认",
     {"file_exists": {"path": "practice/notes.md"},
      "file_contains": {"path": "practice/notes.md", "text": "practice ok"}},
     {}),
    (("edit", "编辑", "替换", "replace", "duplicate"),
     "把 practice/draft.txt 中唯一出现的 TODO 替换为 DONE, 保留其余内容不变",
     {"file_contains": {"path": "practice/draft.txt", "text": "DONE"},
      "file_not_contains": {"path": "practice/draft.txt", "text": "TODO"}},
     {"practice/draft.txt": "header\nTODO\nfooter\n"}),
    (("json", "csv", "格式", "format", "parse"),
     "在工作区创建 practice/data.json, 内容为合法 JSON 且包含键 ok 且值为 true",
     {"file_exists": {"path": "practice/data.json"},
      "file_contains": {"path": "practice/data.json", "text": "\"ok\""}},
     {}),
    (("count", "计数", "log", "日志", "统计"),
     "统计 practice/app.log 中 ERROR 出现的次数, 把数字写入 practice/count.txt",
     {"file_exists": {"path": "practice/count.txt"},
      "file_contains": {"path": "practice/count.txt", "text": "3"}},
     {"practice/app.log": "INFO start\nERROR a\nINFO ok\nERROR b\nERROR c\n"}),
    (("shell", "命令", "command", "script"),
     "在工作区创建 practice/hello.py, 运行它并确认输出包含 hello, 把输出写入 practice/out.txt",
     {"file_exists": {"path": "practice/out.txt"},
      "file_contains": {"path": "practice/out.txt", "text": "hello"}},
     {}),
]
_DEFAULT = _TEMPLATES[0]


def _signals_from(proposals: list[dict], memories: list[dict],
                  runs: list[dict]) -> Counter:
    signals: Counter = Counter()
    for p in proposals or []:
        if p.get("status") in ("rejected", "validation_failed"):
            payload = p.get("payload") or {}
            text = f"{payload.get('title', '')} {payload.get('content', '')}".lower()
            for word in re.findall(r"[a-z_]+|[\u4e00-\u9fff]{2}", text):
                signals[word] += 1
            contract = ((p.get("validation") or {}).get("contract") or {})
            for code in contract.get("reason_codes") or []:
                signals[str(code).lower()] += 2
    for m in memories or []:
        if (m.get("regression_count") or 0) > 0:
            text = f"{m.get('title', '')} {(m.get('content') or {}).get('content', '')}".lower()
            for word in re.findall(r"[a-z_]+|[\u4e00-\u9fff]{2}", text):
                signals[word] += 2
    for r in runs or []:
        if r.get("passed") is False or r.get("status") in ("failed", "error"):
            for word in re.findall(r"[a-z_]+|[\u4e00-\u9fff]{2}",
                                   str(r.get("goal") or r.get("end_reason") or "").lower()):
                signals[word] += 1
    return signals


def failure_distribution(proposals: list[dict] | None = None,
                         memories: list[dict] | None = None,
                         runs: list[dict] | None = None) -> dict:
    """失败分布(M5): 按合同原因码/记忆类型/运行状态统计, 课程据此加权。"""
    from ..memory.typing import canonical_type
    by_reason: Counter = Counter()
    by_type: Counter = Counter()
    for p in proposals or []:
        if p.get("status") in ("rejected", "validation_failed"):
            contract = ((p.get("validation") or {}).get("contract") or {})
            for code in contract.get("reason_codes") or []:
                by_reason[str(code)] += 1
            by_type[canonical_type((p.get("payload") or {}).get("type"))] += 1
    regressed = 0
    for m in memories or []:
        if (m.get("regression_count") or 0) > 0:
            regressed += 1
            by_type[canonical_type(item=m)] += int(m["regression_count"])
    failed_runs = sum(1 for r in runs or []
                      if r.get("passed") is False
                      or r.get("status") in ("failed", "error"))
    total = sum(by_reason.values()) + regressed + failed_runs
    return {"by_reason_code": dict(by_reason.most_common()),
            "by_memory_type": dict(by_type.most_common()),
            "regressed_memories": regressed, "failed_runs": failed_runs,
            "total_failure_signals": total}


def generate_curriculum(proposals: list[dict] | None = None,
                        memories: list[dict] | None = None,
                        runs: list[dict] | None = None,
                        max_tasks: int = 8) -> dict:
    """生成练习任务集(benchmark 任务 JSON 兼容格式)。

    返回 {tasks, signals, note}; 无失败信号时给默认入门课程(仍带验收)。
    """
    signals = _signals_from(proposals or [], memories or [], runs or [])
    distribution = failure_distribution(proposals, memories, runs)
    scored = []
    for idx, (keywords, goal, acceptance, seed) in enumerate(_TEMPLATES):
        score = sum(signals.get(k.lower(), 0) for k in keywords)
        scored.append((score, idx, goal, acceptance, seed, keywords))
    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = [s for s in scored if s[0] > 0] or [scored[0]]
    tasks = []
    total_score = sum(s[0] for s in chosen) or 1
    for score, idx, goal, acceptance, seed, keywords in chosen[:max(1, max_tasks)]:
        digest = hashlib.sha256(goal.encode()).hexdigest()[:8]
        task = {"id": f"curriculum-{idx}-{digest}", "goal": goal,
                "task_type": "curriculum_practice",
                "acceptance": acceptance,
                "curriculum": {"signal_score": score,
                               # M5: 按失败分布加权——占比越高练习重复越多/难度越高
                               "weight": round(score / total_score, 3),
                               "repeats": 1 + int(3 * score / total_score),
                               "difficulty": 1 + int(2 * score / total_score),
                               "matched_keywords": [k for k in keywords
                                                    if signals.get(k.lower())]}}
        if seed:
            task["seed_files"] = seed
        tasks.append(task)
    return {"tasks": tasks,
            "failure_distribution": distribution,
            "signals": dict(signals.most_common(20)),
            "note": "自动课程由失败模式确定性生成; 练习任务带确定性验收, "
                    "是否带来学习收益仍需配对 benchmark 判定"}


def curriculum_json(**kwargs) -> str:
    return json.dumps(generate_curriculum(**kwargs), ensure_ascii=False, indent=2)

# -*- coding: utf-8 -*-
"""benchmark — EVA-005 可重复基准任务集。任务用 JSON 定义, 带确定性验收标准。

任务可选 seed_files: {相对路径: 内容}, 每次运行前写入该次运行的独立工作区,
用于构造"已有文件编辑陷阱"(重复字符串、保留首尾、幂等标记等)这类更难的任务。
"""
from __future__ import annotations

import json
import re

from .acceptance import AcceptanceCriteria


class BenchmarkDataset:
    def __init__(self, source):
        self.tasks = source if isinstance(source, list) else json.load(open(source, encoding="utf-8"))
        if not isinstance(self.tasks, list) or not self.tasks:
            raise ValueError("基准任务集应是非空任务列表")
        seen = set()
        for t in self.tasks:
            if not isinstance(t, dict):
                raise ValueError("基准任务应是对象 {task_id, goal, acceptance}")
            # task_id 会拼进工作区路径, 含 / 或 .. 会越界写种子文件(第79轮探针)
            if not isinstance(t.get("task_id"), str) or not re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_.-]*", t["task_id"]) or ".." in t["task_id"]:
                raise ValueError(f"基准任务 id 不合法(只许字母数字_.-): {t.get('task_id')!r}")
            if t["task_id"] in seen:
                raise ValueError(f"基准任务 id 重复: {t['task_id']}")
            seen.add(t["task_id"])
            if not isinstance(t.get("goal"), str) or not t["goal"].strip():
                raise ValueError(f"基准任务缺少非空 goal: {t.get('task_id')}")
            if not isinstance(t.get("acceptance"), dict) or not t["acceptance"]:
                # 空验收的任务永远 unverified, 配对实验测不出东西
                raise ValueError(f"基准任务缺少非空 acceptance: {t.get('task_id')}")
            AcceptanceCriteria(t["acceptance"])  # 验收类型非法时在加载期就失败
            seed = t.get("seed_files") or {}
            if not isinstance(seed, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in seed.items()):
                raise ValueError(f"基准任务 seed_files 必须是 {{路径: 文本}}: {t.get('task_id')}")

    def __len__(self) -> int:
        return len(self.tasks)

    @property
    def version(self) -> str:
        return f"{len(self.tasks)}-tasks"

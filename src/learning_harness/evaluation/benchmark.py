# -*- coding: utf-8 -*-
"""benchmark — EVA-005 可重复基准任务集。任务用 JSON 定义, 带确定性验收标准。

任务可选 seed_files: {相对路径: 内容}, 每次运行前写入该次运行的独立工作区,
用于构造"已有文件编辑陷阱"(重复字符串、保留首尾、幂等标记等)这类更难的任务。
"""
from __future__ import annotations

import json

from .acceptance import AcceptanceCriteria


class BenchmarkDataset:
    def __init__(self, source):
        self.tasks = source if isinstance(source, list) else json.load(open(source, encoding="utf-8"))
        seen = set()
        for t in self.tasks:
            if t["task_id"] in seen:
                raise ValueError(f"基准任务 id 重复: {t['task_id']}")
            seen.add(t["task_id"])
            if "goal" not in t or "acceptance" not in t:
                raise ValueError(f"基准任务缺少 goal/acceptance: {t.get('task_id')}")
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

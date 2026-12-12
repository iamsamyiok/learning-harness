# -*- coding: utf-8 -*-
"""benchmark — EVA-005 可重复基准任务集。任务用 JSON 定义, 带确定性验收标准。"""
from __future__ import annotations

import json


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

    def __len__(self) -> int:
        return len(self.tasks)

    @property
    def version(self) -> str:
        return f"{len(self.tasks)}-tasks"

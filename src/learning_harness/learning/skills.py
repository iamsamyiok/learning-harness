# -*- coding: utf-8 -*-
"""skills — L4 程序记忆 / LRN-010 技能候选 / LRN-011 批量归纳。

首版技能是声明式的步骤模板(工具名 + 参数), 不含任何可执行代码;
只有引用了已注册工具、且经用户审批的技能才会发布。
"""
from __future__ import annotations

from collections import defaultdict


class SkillCandidate:
    """声明式工作流候选(§7.3): 步骤模板 + Schema + 前置/失败条件 + 工具权限 + 时间预算。"""

    def __init__(self, name: str, description: str, steps: list[dict],
                 input_schema: dict, output_schema: dict,
                 required_tools: list[str], preconditions: list[str],
                 failure_conditions: list[str], max_execution_s: int = 300):
        if not name or not name.strip():
            raise ValueError("技能必须有名称")
        if not steps:
            raise ValueError("技能必须至少有一步")
        for step in steps:
            if not isinstance(step, dict) or not str(step.get("tool", "")).strip():
                raise ValueError("每个步骤必须是含 tool 字段的对象")
        if not 1 <= int(max_execution_s) <= 3600:
            raise ValueError("max_execution_s 必须在 1~3600 之间")
        self.name = name
        self.description = description
        self.steps = steps
        self.input_schema = input_schema
        self.output_schema = output_schema
        self.required_tools = sorted(set(required_tools))
        self.preconditions = preconditions
        self.failure_conditions = failure_conditions
        self.max_execution_s = int(max_execution_s)

    def validate_tools(self, available_tools: list[str]) -> list[str]:
        """返回技能引用但未注册的工具(非空即不可发布)。"""
        return sorted(set(self.required_tools) - set(available_tools))

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "steps": self.steps,
                "input_schema": self.input_schema, "output_schema": self.output_schema,
                "required_tools": self.required_tools, "preconditions": self.preconditions,
                "failure_conditions": self.failure_conditions,
                "max_execution_s": self.max_execution_s}


class BatchInduction:
    """LRN-011: 跨多条轨迹归纳。只对"结构化失败签名"计数, 达到最小支持度才产出候选,
    并保留证据运行编号; 证据等级最高 E2(重复支持), 不自动发布。"""

    def __init__(self, min_support: int = 3):
        self.min_support = min_support

    def induce(self, trajectories: list[dict]) -> list[dict]:
        """trajectories: [{"run_id": str, "failures": [{"tool","code","detail"}]}]"""
        groups: dict[tuple, set] = defaultdict(set)
        examples: dict[tuple, str] = {}
        total = len(trajectories)
        for traj in trajectories:
            run_id = str(traj.get("run_id", ""))
            for f in traj.get("failures", []):
                sig = (str(f.get("tool", "")), str(f.get("code", "")))
                if not sig[0]:
                    continue
                groups[sig].add(run_id)
                examples.setdefault(sig, str(f.get("detail", ""))[:160])
        candidates = []
        for (tool, code), runs in sorted(groups.items()):
            if len(runs) < self.min_support:
                continue
            candidates.append({
                "type": "failure_pattern",
                "title": f"{tool} 反复出现 {code or '失败'}",
                "content": f"工具 {tool} 在 {len(runs)} 次不同运行中出现同一失败({code or '未分类'})。"
                           f"示例: {examples[(tool, code)]}",
                "scope": {"tools": [tool]},
                "evidence_level": "E2",
                "evidence_runs": sorted(runs),
                "sample_note": f"支持度 {len(runs)}/{total} 条轨迹(最小支持度 {self.min_support})",
            })
        return candidates

# -*- coding: utf-8 -*-
"""planning — plan 工具(2026-12-13, B2): 长任务可见进度 + 自我纠偏锚点(对标 Codex update_plan)。

计划状态存在 registry.context["plan_state"](每 run 隔离), 工具结果本身留在对话历史里
供模型回看; 状态全量入事件时间线(plan.updated)可审计。
"""
from __future__ import annotations

from .workspace import tool

_PLAN = {"state": {"steps": [], "done": {}, "note": ""}}  # 进程级(单 run 场景)


def _render(state: dict) -> str:
    if not state.get("steps"):
        return "(无计划)"
    marks = {1: "✓", -1: "✗"}
    out = []
    for i, step in enumerate(state["steps"], 1):
        mark = marks.get(state.get("done", {}).get(i), "·")
        out.append(f"{mark} {i}. {step}")
    if state.get("note"):
        out.append(f"[note] {state['note']}")
    return chr(10).join(out)


@tool("plan",
      "维护当前任务的计划: 先写 steps 列表, 之后用 mark_done/mark_failed 标记进度。"
      "长任务建议先调用本工具立计划, 每完成一步标记一次。",
      args={"steps": ("list", False), "mark_done": ("int", False),
            "mark_failed": ("int", False), "note": ("str", False)},
      risk="low", side_effects=False, approval="never", idempotent=True)
def plan(workspace_root: str, args: dict) -> str:
    state = _PLAN.setdefault("state", {"steps": [], "done": {}})
    if args.get("steps"):
        state["steps"] = [str(s) for s in args["steps"]]
        state["done"] = {}
    if args.get("mark_done"):
        state["done"][int(args["mark_done"])] = 1
    if args.get("mark_failed"):
        state["done"][int(args["mark_failed"])] = -1
    if args.get("note"):
        state["note"] = str(args["note"])[:200]
    return _render(state)

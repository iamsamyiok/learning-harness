# -*- coding: utf-8 -*-
"""delegate — 子 agent 委派工具(0.19.0 对标 Claude Code 子 agent)。

主 agent 把自包含子任务交给隔离上下文的子 agent: 子运行有自己的轨迹,
带检查标准时同样过学习合同(验收通过才 verified_success)。深度上限 1,
子 agent 不能再委派, 防递归爆炸。实际执行由 run_service 注入的回调完成。
"""
from __future__ import annotations

from .workspace import ToolError, tool


@tool("agent.delegate",
      "委派自包含子任务给子 agent(隔离上下文), 返回摘要; check 写人话检查标准。",
      args={"goal": ("str", True), "check": ("str", False)},
      risk="medium", side_effects=True, approval="never", idempotent=False)
def agent_delegate(workspace_root, args):
    fn = (args.get("_ctx") or {}).get("delegate_fn")
    if fn is None:
        raise ToolError("子 agent 委派在此上下文不可用(已达深度上限或未启用)")
    return fn(args["goal"], args.get("check") or "")

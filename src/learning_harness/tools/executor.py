# -*- coding: utf-8 -*-
"""executor — 工具执行器(TOOL-006/007): 参数校验 → 线程执行 → 超时保护。"""
from __future__ import annotations

import threading
import time

from .workspace import ToolError, ToolUncertain, validate_args


WEB_TOOL_TIMEOUT_S = 20  # 联网工具硬封顶: 内部预算 15s + 余量, 绝不拖 120s


class ToolExecutor:
    """在授权上下文中执行工具。超时后线程无法强制终止(仅弃权), 因此有副作用的工具
    自身必须带子进程/IO 超时; 超时的副作用工具状态记为 uncertain。"""

    def __init__(self, registry, timeout_s: int = 120):
        self.registry = registry
        self.timeout_s = timeout_s

    def execute(self, name: str, args: dict, cancel_check=None) -> tuple[str, dict]:
        """返回 (输出, 元信息)。参数不合法时抛 ToolError —— 工具不会被执行。"""
        tool = self.registry.get(name)
        if tool is None:
            raise ToolError(f"未注册的工具: {name}")
        clean, errors, dropped = validate_args(tool["args"], args or {})
        if errors:
            raise ToolError("参数校验失败: " + "; ".join(errors))
        clean["_ctx"] = dict(self.registry.context)
        holder: dict = {}

        def run():
            try:
                holder["out"] = str(tool["fn"](self.registry.workspace_root, clean))
            except Exception as e:  # ToolError / ToolUncertain / 其他
                holder["err"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        # 分段等待(2026-12-21): 点停止不用等工具超时(最长 120s)。
        # 线程杀不掉: 有副作用记 uncertain(绝不重放), 只读直接弃权。
        if name.startswith("web."):
            limit = min(self.timeout_s, WEB_TOOL_TIMEOUT_S)
        elif name == "agent.delegate":
            limit = max(self.timeout_s, 600)  # 子 agent 是完整子运行, 给足时间
        else:
            limit = self.timeout_s
        deadline = time.monotonic() + limit
        while t.is_alive():
            t.join(timeout=0.2)
            if t.is_alive() and cancel_check and cancel_check():
                if tool["side_effects"]:
                    raise ToolUncertain(f"工具 {name} 执行中被停止, 结果不确定")
                raise ToolError(f"工具 {name} 已停止")
            if time.monotonic() >= deadline:
                break
        if t.is_alive():
            if tool["side_effects"]:
                raise ToolUncertain(f"工具 {name} 超过 {limit}s 未返回, 结果不确定")
            raise ToolError(f"工具 {name} 超时({limit}s), 已快速放弃; "
                            "联网失败就换来源或用已有结果作答, 不要重试同一调用")
        if "err" in holder:
            raise holder["err"]
        return holder.get("out", ""), {"dropped_args": dropped}

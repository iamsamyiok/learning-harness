# -*- coding: utf-8 -*-
"""registry — 工具注册表(TOOL-001): 每个工具有参数 Schema、风险、副作用、审批声明。"""
from __future__ import annotations

from . import workspace
from . import shell as _shell  # noqa: F401  注册副作用: shell.run 进 workspace.TOOLS
from . import bgshell as _bg  # noqa: F401  注册副作用: 后台 shell 三件套
from . import planning as _pl  # noqa: F401  注册副作用: plan 工具
from . import web as _web  # noqa: F401  注册副作用: web.fetch/web.search 进 workspace.TOOLS
from . import git_tools as _git  # noqa: F401  注册副作用: git 只读三件套
from . import delegate as _delegate  # noqa: F401  注册副作用: agent.delegate 子 agent 委派


class ToolRegistry:
    """只注册明确允许的工具。默认集合 = MVP 工具面 + shell.run(2026-12-13 起, approval=always 闸)。"""

    def __init__(self, workspace_root: str, extra_tools: dict | None = None,
                 context: dict | None = None, disabled: list[str] | None = None):
        self.workspace_root = workspace_root
        self.context = dict(context or {})
        self._tools = {k: v for k, v in workspace.TOOLS.items() if k not in set(disabled or [])}
        if extra_tools:
            self._tools.update(extra_tools)

    def specs(self) -> list[dict]:
        out = []
        for name, t in sorted(self._tools.items()):
            args = {k: {"type": typ, "required": req} for k, (typ, req) in t["args"].items()}
            out.append({"name": name, "description": t["description"], "arguments": args,
                        "risk": t["risk"], "side_effects": t["side_effects"],
                        "approval": t["approval"], "idempotent": t["idempotent"]})
        return out

    def get(self, name: str) -> dict | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

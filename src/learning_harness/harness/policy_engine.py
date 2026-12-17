# -*- coding: utf-8 -*-
"""policy_engine — 确定性权限引擎(§9.1 行动权限门)。

决策只有三种: allow / deny / approval_required。
本引擎的规则只来自用户配置; 模型输出、记忆、学习提案都无法放宽它(GOV-008)。
"""
from __future__ import annotations

from ..tools.workspace import ToolError, resolve_in_workspace

DANGEROUS_PATTERNS = [
    "rm -rf", "rm -fr", "rmdir /s", "del /f /s /q", "remove-item -recurse",
    "mkfs", "dd if=", "format c:", "shutdown", "reg add", "reg delete",
    "git push", "git push", "npm publish", "cargo publish", ":(){ :|:& };:",
]


class Decision:
    __slots__ = ("decision", "reason", "needs_overwrite")

    def __init__(self, decision: str, reason: str = "", needs_overwrite: bool = False):
        self.decision = decision  # allow | deny | approval_required
        self.reason = reason
        self.needs_overwrite = needs_overwrite

    def __iter__(self):
        # 兼容 `decision, reason = policy.decide(...)` 的解包写法
        return iter((self.decision, self.reason))


class PolicyEngine:
    def __init__(self, workspace_root: str, approval_policy: str = "dangerous",
                 allowed_tools: list[str] | None = None,
                 denied_tools: list[str] | None = None,
                 tool_meta: dict | None = None, autonomy: str = "review"):
        """approval_policy: dangerous(仅覆盖文件/危险文本需审批) | all(全部审批) | yolo(全放行)
        tool_meta: {工具名: {"approval": never|overwrite|always}} —— 来自 ToolRegistry.specs()。"""
        if approval_policy not in ("dangerous", "all", "yolo"):
            raise ValueError(f"未知审批策略: {approval_policy}")
        self.autonomy = autonomy
        self.workspace_root = workspace_root
        self.approval_policy = approval_policy
        self.allowed_tools = set(allowed_tools) if allowed_tools else None
        self.denied_tools = set(denied_tools or [])
        self.tool_meta = {k: dict(v) for k, v in (tool_meta or {}).items()}

    def decide(self, tool_name: str, args: dict | None = None) -> Decision:
        args = args or {}
        if tool_name in self.denied_tools:
            return Decision("deny", f"工具已被用户禁用: {tool_name}")
        if self.allowed_tools is not None and tool_name not in self.allowed_tools:
            return Decision("deny", f"工具不在用户允许清单内: {tool_name}")

        # 资源范围: 路径参数必须落在授权工作区内
        for key in ("path", "subdir"):
            if key in args:
                try:
                    resolve_in_workspace(self.workspace_root, str(args[key]))
                except ToolError as e:
                    return Decision("deny", str(e))

        if self.approval_policy == "yolo":
            return Decision("allow", "yolo")

        meta = self.tool_meta.get(tool_name, {})
        if self.approval_policy == "all" or meta.get("approval") == "always":
            return Decision("approval_required", "审批策略要求该工具逐次确认")

        if meta.get("approval") == "overwrite" and "path" in args:
            try:
                target = resolve_in_workspace(self.workspace_root, str(args["path"]))
            except ToolError:
                target = None
            if target is not None and target.exists():
                return Decision("approval_required",
                                f"覆盖已存在的文件: {args['path']}", needs_overwrite=True)

        # 自由文本参数里的危险命令模式(给未来 shell 类工具和委托提示词兜底)
        for key in ("command", "prompt"):
            text = str(args.get(key, "")).lower()
            hit = next((p for p in DANGEROUS_PATTERNS if p in text), None)
            if hit:
                return Decision("approval_required", f"包含危险命令模式: {hit}")
        return Decision("allow")

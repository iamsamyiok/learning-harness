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
    "git push", "npm publish", "cargo publish", ":(){ :|:& };:",
]
# 0.14.1 工作文件夹信任区: 区内读写删/命令默认放行不弹确认(轨迹+备份+长驻拦截保留);
# 系统级破坏命令永远拦截; 指向区外/对外发布的才要确认。
SYSTEM_DENY_PATTERNS = ["mkfs", "dd if=", "format c:", "format d:", "shutdown",
                        "reg add", "reg delete", ":(){ :|:& };:", "diskpart"]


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

        # 系统级破坏命令永远拦截, 信任区也不放行
        cmd_text = str(args.get("command", "")).lower()
        hit = next((p for p in SYSTEM_DENY_PATTERNS if p in cmd_text), None)
        if hit:
            return Decision("deny", f"系统级危险命令已拦截: {hit}")

        meta = self.tool_meta.get(tool_name, {})
        if self.approval_policy == "all":
            return Decision("approval_required", "审批策略要求该工具逐次确认")

        # 工作文件夹信任区(dangerous 策略默认): 区内文件读写删、覆盖、命令
        # 默认放行不弹确认; 路径已在上面校验落在区内, 区外已 deny。
        # 只有指向区外/对外发布的命令才要确认。
        for key in ("command", "prompt"):
            text = str(args.get(key, "")).lower()
            if any(p in text for p in ("git push", "npm publish", "cargo publish")):
                return Decision("approval_required", "这是对外发布操作, 需要你确认")
            if "rm -rf /" in text or "rm -fr /" in text:
                return Decision("approval_required", "这是删除工作文件夹外的内容, 需要你确认")
            if "../" in text or "..\\" in text:
                return Decision("approval_required", "命令里有跳出工作文件夹的路径, 需要你确认")
        if meta.get("approval") == "overwrite" and "path" in args:
            try:
                target = resolve_in_workspace(self.workspace_root, str(args["path"]))
            except ToolError:
                target = None
            if target is not None and target.exists():
                # 区内覆盖默认放行(改前备份), 只标记需要 overwrite 语义
                return Decision("allow", "工作文件夹内覆盖, 默认放行(改前备份)",
                                needs_overwrite=True)
        return Decision("allow", "工作文件夹内操作, 默认放行")

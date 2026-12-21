# -*- coding: utf-8 -*-
"""acceptance — 任务验收(§27.1): 模型自述完成 ≠ 验证成功。

每条标准做确定性检查; 全部通过才算 verified_success。没有验收标准的任务
只能记为 unverified —— 哪怕模型说"已完成"。
"""
from __future__ import annotations

import os

from ..tools.workspace import ToolError, resolve_in_workspace, safe_eval

KINDS = ("file_exists", "file_not_exists", "file_contains", "file_not_contains",
         "output_contains", "output_not_contains", "output_regex", "deterministic_check",
         "tool_used", "code_example_ran")

# 编程例子产物认这些扩展名(0.15.2: "实际例子编程计算"自动检查)
CODE_EXTENSIONS = (".py", ".js", ".ts", ".mjs", ".cjs", ".java", ".c", ".cpp",
                   ".cs", ".go", ".rs", ".rb", ".php", ".sh", ".ps1", ".bat",
                   ".ipynb", ".r", ".jl", ".lua", ".pl")

CRITERIA_HELP = {
    "file_exists": {"path": "工作区内相对路径"},
    "file_not_exists": {"path": "工作区内相对路径"},
    "file_contains": {"path": "相对路径", "text": "应包含的文本"},
    "file_not_contains": {"path": "相对路径", "text": "不应出现的文本"},
    "output_contains": {"text": "最终回复应包含的文本"},
    "output_not_contains": {"text": "最终回复不应包含的文本"},
    "output_regex": {"pattern": "最终回复应匹配的正则"},
    "deterministic_check": {"python_expr": "数值表达式, 如 2 + 2 == 4"},
    "tool_used": {"tool": "必须真实调用过的工具名", "min_calls": "最少调用次数(默认1)"},
    "code_example_ran": {"extensions": "可选: 认的代码文件扩展名列表, 默认常见编程语言"},
}


def _kind(key: str) -> str:
    if key in KINDS:
        return key
    stem = key.rsplit("_", 1)[0]  # file_exists_2 → file_exists
    return stem if stem in KINDS else ""


def _read(workspace_root: str, rel: str) -> tuple[str, str | None]:
    """读工作区文件, 返回 (state, text)。P0-2(2026-12-17 复盘): 缺失≠不可读≠越界,
    三态必须区分, 否则 file_not_exists 会把不可读当不存在、file_not_contains
    会在文件缺失时空通过。state: ok=真实读到 | missing=确认缺失 | error=未知(越界/IO失败)"""
    try:
        target = resolve_in_workspace(workspace_root, str(rel))
    except ToolError:
        return "error", None  # 路径越界/非法 → 不可作为验收对象, 状态未知
    try:
        if not target.exists() or not target.is_file():
            return "missing", None
        return "ok", target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "error", None


class AcceptanceCriteria:
    def __init__(self, criteria: dict | None):
        self.criteria = {}
        for key, spec in (criteria or {}).items():
            if not _kind(key):
                raise ValueError(f"未知验收标准类型: {key} (可用: {', '.join(KINDS)})")
            self.criteria[key] = {"text": spec} if isinstance(spec, str) else dict(spec or {})

    def evaluate(self, result: dict, workspace_root: str) -> dict:
        checks = []
        reply = str(result.get("reply") or "")
        for key, spec in self.criteria.items():
            kind = _kind(key)
            try:
                passed, detail = self._check(kind, spec, reply, workspace_root, result)
            except Exception as e:  # 验收器自身出错 → 该项不通过, 不抛出
                passed, detail = False, f"验收器错误: {type(e).__name__}"
            checks.append({"name": key, "passed": bool(passed), "detail": str(detail)[:200]})
        if not checks:
            return {"outcome": "unverified", "passed": None, "checks": [],
                    "note": "未提供验收标准: 模型自述完成, 未经核实"}
        passed = all(c["passed"] for c in checks)
        failed = [c["name"] for c in checks if not c["passed"]]
        return {"outcome": "verified_success" if passed else "unverified", "passed": passed,
                "checks": checks, "failed": failed,
                "note": "全部确定性检查通过" if passed else f"未通过: {', '.join(failed)}"}

    def _check(self, kind: str, spec: dict, reply: str, workspace_root: str, result: dict):
        if kind in ("file_exists", "file_not_exists", "file_contains", "file_not_contains"):
            state, text = _read(workspace_root, spec.get("path", ""))
            path = spec.get("path")
            if kind == "file_exists":
                ok = state == "ok"  # P0-2: 真实读到才算存在(缺失/不可读/越界都不过)
                return ok, f"{path} 状态={state}"
            if kind == "file_not_exists":
                # P0-2: 只有确认缺失才通过; 未知状态(不可读/越界)判不过(fail-closed)
                ok = state == "missing"
                return ok, (f"{path} 状态={state}" if ok
                            else f"{path} 状态={state}, 未知状态不得视为不存在")
            has = state == "ok" and str(spec.get("text", "")) in (text or "")
            if kind == "file_contains":
                return has, f"{path} 状态={state}, {'包含' if has else '不包含'} {spec.get('text', '')!r}"
            # P0-2: 文件必须真实可读才有资格通过禁词检查(缺失不再空通过)
            ok = state == "ok" and not has
            return ok, f"{path} 状态={state}, {'仍包含' if has else '不包含'} {spec.get('text', '')!r}"
        needle = str(spec.get("text", ""))
        low = reply.lower()
        if kind == "output_contains":
            return needle.lower() in low, f"回复{'包含' if needle.lower() in low else '不包含'} {needle!r}"
        if kind == "output_not_contains":
            return needle.lower() not in low, f"回复{'仍包含' if needle.lower() in low else '不包含'} {needle!r}"
        if kind == "output_regex":
            import re
            return re.search(str(spec.get("pattern", "")), reply) is not None, spec.get("pattern", "")
        if kind == "deterministic_check":
            return bool(safe_eval(str(spec.get("python_expr", "False")))), spec.get("python_expr", "")
        if kind == "tool_used":
            tool = str(spec.get("tool", ""))
            try:
                min_calls = max(1, int(spec.get("min_calls", 1) or 1))
            except (TypeError, ValueError):
                min_calls = 1
            # 只认真实执行成功过的调用; 旧结果没有 tools_succeeded 字段时退回 tools_used
            # (空列表是"一次都没成功", 不能误当旧结果回退)
            src = result["tools_succeeded"] if "tools_succeeded" in result \
                else result.get("tools_used")
            used = [str(n) for n in (src or [])]
            n = sum(1 for t in used if t == tool)
            return (bool(tool) and n >= min_calls,
                    f"工具 {tool or '(未指定)'} 实际调用 {n} 次(要求≥{min_calls})")
        if kind == "code_example_ran":
            # 编程例子必须落成文件且真实运行成功, 只在回复里列概念不算。
            exts = tuple(str(e).lower() for e in (spec.get("extensions") or CODE_EXTENSIONS))
            artifacts = [str(a) for a in (result.get("artifacts") or [])]
            code_files = [a for a in artifacts if a.lower().endswith(exts)]
            readable = [a for a in code_files if _read(workspace_root, a)[0] == "ok"]
            src = result["tools_succeeded"] if "tools_succeeded" in result \
                else result.get("tools_used")
            succeeded = [str(n) for n in (src or [])]
            ran = "shell.run" in succeeded
            ok = bool(readable) and ran
            detail = (f"代码文件 {readable[0] if readable else '无'}; "
                      f"真实运行{'成功' if ran else '未成功/未运行'}")
            return ok, detail
        return False, "未知标准"

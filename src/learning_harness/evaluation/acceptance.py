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
         "tool_used")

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
}


def _kind(key: str) -> str:
    if key in KINDS:
        return key
    stem = key.rsplit("_", 1)[0]  # file_exists_2 → file_exists
    return stem if stem in KINDS else ""


def _read(workspace_root: str, rel: str) -> str | None:
    try:
        target = resolve_in_workspace(workspace_root, str(rel), must_exist=True)
        return target.read_text(encoding="utf-8", errors="replace")
    except (ToolError, OSError):
        return None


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
            text = _read(workspace_root, spec.get("path", ""))
            exists = text is not None
            if kind == "file_exists":
                return exists, f"{spec.get('path')} {'存在' if exists else '不存在'}"
            if kind == "file_not_exists":
                return not exists, f"{spec.get('path')} {'不存在' if not exists else '仍存在'}"
            has = exists and str(spec.get("text", "")) in text
            if kind == "file_contains":
                return has, f"{spec.get('path')} {'包含' if has else '不包含'} {spec.get('text', '')!r}"
            return not has, f"{spec.get('path')} {'仍包含' if has else '不包含'} {spec.get('text', '')!r}"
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
            used = [str(n) for n in (result.get("tools_used") or [])]
            n = sum(1 for t in used if t == tool)
            return (bool(tool) and n >= min_calls,
                    f"工具 {tool or '(未指定)'} 实际调用 {n} 次(要求≥{min_calls})")
        return False, "未知标准"

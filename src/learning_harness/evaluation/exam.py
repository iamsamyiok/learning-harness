# -*- coding: utf-8 -*-
"""exam — 失败转考题: 失败轨迹一键转评估用例, 不可变 Run Bundle,
下一轮改进必须先过考题(门禁)。

设计:
- Run Bundle: 一次运行的不可变快照(任务/运行/事件/工具调用/验收),
  内容哈希 sha256 封印; 落盘后只读, 内容被改动时 verify 失败。
- 失败转考题: 从失败 Bundle 生成 benchmark 任务(goal + 原验收标准),
  task_id 由 Bundle 哈希派生, 同一失败重复转只产生同一道考题。
- 考题门禁: 给定一轮评估结果 {task_id: passed}, 全部考题通过才放行;
  缺考/未过一律不放行(fail closed)。改进流程先跑考题再谈新功能。
- 密钥不进 Bundle: 写入前递归剔除疑似密钥字段。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

_SECRET_KEY = re.compile(r"(api[_-]?key|token|secret|password|authorization)", re.I)


def _scrub(value):
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items() if not _SECRET_KEY.search(str(k))}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _canonical(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str).encode("utf-8")


@dataclass(frozen=True)
class RunBundle:
    """不可变运行快照。frozen + 内容哈希, 改任何字段哈希即变。"""
    run_id: str
    task: dict
    run: dict
    events: tuple
    tool_calls: tuple
    evaluations: tuple
    bundle_hash: str

    @classmethod
    def create(cls, run_id, task, run, events, tool_calls, evaluations):
        payload = _scrub({
            "run_id": run_id, "task": task or {}, "run": run or {},
            "events": list(events or []), "tool_calls": list(tool_calls or []),
            "evaluations": list(evaluations or [])})
        digest = hashlib.sha256(_canonical(payload)).hexdigest()
        return cls(run_id=run_id, task=payload["task"], run=payload["run"],
                   events=tuple(payload["events"]),
                   tool_calls=tuple(payload["tool_calls"]),
                   evaluations=tuple(payload["evaluations"]),
                   bundle_hash=digest)

    def payload(self) -> dict:
        return {"run_id": self.run_id, "task": self.task, "run": self.run,
                "events": list(self.events), "tool_calls": list(self.tool_calls),
                "evaluations": list(self.evaluations)}

    def verify(self) -> bool:
        return hashlib.sha256(_canonical(_scrub(self.payload()))).hexdigest() == self.bundle_hash

    def to_dict(self) -> dict:
        return {**self.payload(), "bundle_hash": self.bundle_hash}

    @classmethod
    def from_dict(cls, d: dict) -> "RunBundle":
        b = cls(run_id=d["run_id"], task=d.get("task") or {}, run=d.get("run") or {},
                events=tuple(d.get("events") or []),
                tool_calls=tuple(d.get("tool_calls") or []),
                evaluations=tuple(d.get("evaluations") or []),
                bundle_hash=d.get("bundle_hash", ""))
        if not b.verify():
            raise ValueError("Run Bundle 哈希校验失败: 内容已被改动, 拒绝使用")
        return b

    @property
    def failed(self) -> bool:
        if str(self.run.get("status", "")).lower() in ("failed", "error", "stalled", "budget"):
            return True
        return any(not (e.get("result") or {}).get("passed", True)
                   for e in self.evaluations if isinstance(e, dict))


def failure_to_exam(bundle: RunBundle) -> dict:
    """失败轨迹一键转评估用例(benchmark 任务格式, 可直接喂 BenchmarkDataset)。"""
    if not bundle.verify():
        raise ValueError("Run Bundle 哈希校验失败, 不能转考题")
    if not bundle.failed:
        raise ValueError("这次运行没有失败, 不需要转考题")
    acceptance = {}
    for e in bundle.evaluations:
        crit = e.get("criteria") if isinstance(e, dict) else None
        if isinstance(crit, dict) and crit:
            acceptance = crit
            break
    goal = (bundle.task.get("goal") or "").strip()
    if not goal:
        raise ValueError("Bundle 缺少任务目标, 不能转考题")
    if not acceptance:
        raise ValueError("Bundle 缺少验收标准, 考题必须有确定性验收")
    return {
        "task_id": f"exam-{bundle.bundle_hash[:12]}",
        "goal": goal,
        "acceptance": acceptance,
        "task_type": bundle.task.get("task_type", "exam"),
        "source_run_id": bundle.run_id,
        "source_bundle_hash": bundle.bundle_hash,
        "failure": {
            "run_status": bundle.run.get("status"),
            "end_reason": bundle.run.get("end_reason"),
            "failed_checks": [
                c.get("name") for e in bundle.evaluations
                for c in ((e.get("result") or {}).get("checks") or [])
                if isinstance(c, dict) and not c.get("passed")],
        },
    }


class ExamStore:
    """考题库: Bundle 与考题落盘只写一次, 已存在且内容不同直接拒绝覆盖。"""

    def __init__(self, root):
        self.root = Path(root)
        (self.root / "bundles").mkdir(parents=True, exist_ok=True)
        (self.root / "exams").mkdir(parents=True, exist_ok=True)

    def _write_once(self, path: Path, obj: dict) -> Path:
        data = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)
        if path.exists():
            if path.read_text(encoding="utf-8") != data:
                raise ValueError(f"考题库不可变: {path.name} 已存在且内容不同, 拒绝覆盖")
            return path
        path.write_text(data, encoding="utf-8")
        try:
            os.chmod(path, 0o444)
        except OSError:
            pass
        return path

    def add_failure(self, bundle: RunBundle) -> dict:
        exam = failure_to_exam(bundle)
        self._write_once(self.root / "bundles" / f"{bundle.bundle_hash}.json",
                         bundle.to_dict())
        self._write_once(self.root / "exams" / f"{exam['task_id']}.json", exam)
        return exam

    def list_exams(self) -> list[dict]:
        out = []
        for p in sorted((self.root / "exams").glob("*.json")):
            out.append(json.loads(p.read_text(encoding="utf-8")))
        return out

    def load_bundle(self, bundle_hash: str) -> RunBundle:
        if not re.fullmatch(r"[0-9a-f]{64}", str(bundle_hash or "")):
            raise ValueError("bundle_hash 应是 64 位十六进制哈希")
        p = self.root / "bundles" / f"{bundle_hash}.json"
        return RunBundle.from_dict(json.loads(p.read_text(encoding="utf-8")))

    def gate(self, results: dict) -> dict:
        """改进门禁: 全部考题通过才放行, 缺考/未过不放行。"""
        exams = self.list_exams()
        missing = [e["task_id"] for e in exams if e["task_id"] not in results]
        failed = [e["task_id"] for e in exams
                  if e["task_id"] in results and not results[e["task_id"]]]
        return {"passed": not missing and not failed, "total": len(exams),
                "missing": missing, "failed": failed}

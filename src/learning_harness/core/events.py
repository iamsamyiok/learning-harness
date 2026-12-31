# -*- coding: utf-8 -*-
"""events — 事件流标准化(借 freehand-rs ctl 事件流思想, 2026-12-30)。

此前事件只有内部 (event_type, payload): 网页阶段行、CLI 阶段行、日志
各翻各的, 外部 Agent/脚本无稳定契约可读。现统一 schema `lh.event/1`:

  {schema, ts, run_id, seq, type, phase, summary, data}

- type 沿用既有稳定 event_type(tool.proposed / model.failover / …),
  另补 route_switch 别名语义由 model.failover 承载, 不另造词;
- phase/summary 来自 progress.humanize_event 的人话阶段(全过程可感知),
  无人话映射时 phase 取 type 前缀、summary 为空, 不瞎编;
- data 深度脱敏+截断: 密钥形态打码、长文本截断、嵌套限深限宽,
  工具参数只留目标摘要(args 不整包外发)。事件流可安全贴给人排查、
  可被其他 Agent 消费, 不含 Key/全文。
纯函数 + JSONL 落盘 sink, 无 IO 副作用进主流程(sink 失败吞掉)。
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from .logsys import redact

SCHEMA = "lh.event/1"
_MAX_STR = 300
_MAX_ITEMS = 12
_MAX_DEPTH = 4
# 精确匹配: prompt_tokens 这类计数键不能误伤(真跑事件流实测)
_SECRET_KEYS = {"api_key", "apikey", "access_token", "auth_token",
                "refresh_token", "secret", "password", "authorization",
                "key", "token"}


def _clean(value, depth: int = 0):
    if depth > _MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:_MAX_ITEMS]:
            ks = str(k)[:60]
            if ks.lower() in _SECRET_KEYS or ks.lower().endswith(
                    ("_api_key", "_secret", "_password")):
                out[ks] = "***"
            elif ks == "args" and isinstance(v, dict):
                # 工具参数不整包外发: 只留目标摘要(路径/命令/搜索词截断脱敏)
                from ..harness.progress import tool_target
                out["target"] = redact(tool_target(v))[:160]
            else:
                out[ks] = _clean(v, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [_clean(v, depth + 1) for v in list(value)[:_MAX_ITEMS]]
    if isinstance(value, str):
        s = redact(value)
        return s if len(s) <= _MAX_STR else s[:_MAX_STR] + "…"
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact(str(value))[:_MAX_STR]


def normalize_event(run_id: str, event_type: str, payload: dict | None,
                    seq: int | None = None, ts: str | None = None) -> dict:
    """内部事件 → lh.event/1。payload 原样不外发, 经 _clean 脱敏截断。"""
    from ..harness.progress import humanize_event
    stage = None
    try:
        stage = humanize_event(event_type, payload or {})
    except Exception:
        stage = None
    return {
        "schema": SCHEMA,
        "ts": ts or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "run_id": str(run_id or ""),
        "seq": seq,
        "type": str(event_type or ""),
        "phase": (stage or {}).get("phase") or str(event_type or "").split(".")[0],
        "summary": redact((stage or {}).get("text") or "")[:200],
        "waiting_for": (stage or {}).get("waiting_for") or "",
        "done": bool((stage or {}).get("done")),
        "data": _clean(payload or {}),
    }


class JsonlEventSink:
    """把标准化事件逐行追加到 JSONL 文件(ctl 任务事件流)。
    线程安全; 写失败吞掉——事件流不能成为新的故障源。"""

    def __init__(self, path: str | Path, run_id: str = "", bus=None):
        self.path = Path(path)
        self.run_id = run_id
        self._seq = 0
        self._lock = threading.Lock()
        # 事件推送(Quick 项5): 有订阅者时事件产生即推送并记延迟,
        # 监控方不用轮询; bus 失败不挡落盘
        if bus is None:
            from ..harness.event_push import EventBus
            bus = EventBus()
        self.bus = bus
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

    def __call__(self, event_type: str, payload: dict | None) -> dict:
        with self._lock:
            self._seq += 1
            ev = normalize_event(self.run_id, event_type, payload,
                                 seq=self._seq)
            try:
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError:
                pass
            self.bus.publish(ev)
            return ev


def read_events(path: str | Path, limit: int = 200) -> list[dict]:
    """读 JSONL 事件流(坏行跳过); 只保留 lh.event/1 形态的行。"""
    p = Path(path)
    if not p.exists():
        return []
    out: list[dict] = []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for raw in lines[-max(1, int(limit)) * 2:]:
        try:
            ev = json.loads(raw)
        except ValueError:
            continue
        if isinstance(ev, dict) and ev.get("schema") == SCHEMA:
            out.append(ev)
    return out[-max(1, int(limit)):]

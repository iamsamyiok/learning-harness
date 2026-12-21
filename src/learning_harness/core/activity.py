# -*- coding: utf-8 -*-
"""activity — 全过程用户可感知: 统一活动中心。

任何时刻用户能知道: 在做什么、做到哪、等什么、学到了什么。
- publish(): 人话事件进时间线 + 同步写日志(界面与日志一致, 可复制排查)
- background: 定时/dreaming/更新等后台状态不静默, 顶部状态条可见
- snapshot(): 当前阶段 + 后台状态 + 最近时间线, 界面轮询/SSE 共用
纯内存、线程安全、有界(时间线封顶), 不存密钥/全文(文案由调用方截断)。
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

_MAX_TIMELINE = 300

# 阶段 → 日志 stage(与 logsys 既有环节对齐, 界面日志页可按环节筛)
PHASE_LOG_STAGE = {
    "startup": "startup", "config": "config", "retrieving": "learning",
    "thinking": "model", "tool": "tool", "checking": "acceptance",
    "reflecting": "learning", "learning": "learning",
    "waiting_user": "ui", "update": "update", "scheduler": "scheduler",
    "dreaming": "dreaming", "done": "ui", "error": "system",
}


class ActivityCenter:
    """进程内活动中心: 当前阶段、后台状态、事件时间线。"""

    def __init__(self, log_fn=None):
        self._lock = threading.Lock()
        self._seq = 0
        self._timeline: list[dict] = []
        self._current: dict = {"phase": "startup", "text": "正在启动",
                               "waiting_for": "启动", "done": False, "detail": ""}
        self._started = time.monotonic()
        self._phase_started = self._started
        self._background: dict[str, dict] = {
            "scheduler": {"label": "定时任务", "state": "idle",
                          "text": "定时任务待命"},
            "dreaming": {"label": "空闲整理", "state": "idle",
                         "text": "空闲整理待命"},
            "update": {"label": "版本更新", "state": "idle",
                       "text": "还没检查更新"},
        }
        self._log_fn = log_fn

    def publish(self, phase: str, text: str, *, waiting_for: str = "",
                done: bool = False, detail: str = "", level: str = "INFO",
                background: str | None = None) -> dict:
        now = time.monotonic()
        with self._lock:
            self._seq += 1
            if phase != self._current.get("phase") or done:
                self._phase_started = now
            ev = {"seq": self._seq, "phase": phase, "text": text,
                  "waiting_for": waiting_for, "done": done, "detail": detail,
                  "at": datetime.now(timezone.utc).isoformat(),
                  "clock": datetime.now().astimezone().strftime("%H:%M:%S"),
                  "elapsed_ms": int((now - self._started) * 1000)}
            self._timeline.append(ev)
            del self._timeline[:-_MAX_TIMELINE]
            if background:
                slot = self._background.setdefault(
                    background, {"label": background, "state": "idle", "text": ""})
                slot.update(state="done" if done else "running", text=text)
            else:
                self._current = {k: ev[k] for k in
                                 ("phase", "text", "waiting_for", "done", "detail")}
        if self._log_fn is not None:
            try:
                self._log_fn(PHASE_LOG_STAGE.get(phase, "ui"), level,
                             text + (f" — {detail}" if detail else ""))
            except Exception:
                pass  # 日志失败不拖垮主流程
        return ev

    def set_background(self, key: str, state: str, text: str) -> None:
        with self._lock:
            slot = self._background.setdefault(
                key, {"label": key, "state": "idle", "text": ""})
            slot.update(state=state, text=text)

    def snapshot(self, timeline_limit: int = 80) -> dict:
        now = time.monotonic()
        with self._lock:
            _now = datetime.now().astimezone()
            return {
                "server_time": _now.isoformat(),
                "server_clock": _now.strftime("%H:%M:%S"),
                "current": dict(self._current),
                "phase_elapsed_ms": int((now - self._phase_started) * 1000),
                "uptime_ms": int((now - self._started) * 1000),
                "background": {k: dict(v) for k, v in self._background.items()},
                "timeline": list(self._timeline[-timeline_limit:]),
                "seq": self._seq,
            }

    def events_since(self, seq: int) -> list[dict]:
        with self._lock:
            return [e for e in self._timeline if e["seq"] > seq]


def learning_decision_lines(reflection: dict | None) -> list[str]:
    """学习判定人话: 学到什么、为什么丢掉, 一句话一条(界面与日志共用)。"""
    refl = reflection or {}
    lines: list[str] = []
    if not refl.get("triggered"):
        label = refl.get("reason_label") or ""
        if label:
            lines.append(f"这次没总结经验: {label}")
        return lines
    for p in refl.get("proposals") or []:
        title = str(p.get("title") or "一条经验")[:60]
        status = str(p.get("status") or "")
        reason = str((p.get("decision") or {}).get("reason_label")
                     or p.get("reason_label") or "")
        if status in ("monitored", "active", "merged_support"):
            lines.append(f"学到了「{title}」, 已留下来试用")
        elif status == "pending_review":
            lines.append(f"学到了「{title}」, 先放着等验证")
        elif status in ("rejected", "validation_failed"):
            lines.append(f"「{title}」没留下来" + (f": {reason}" if reason else ""))
        else:
            lines.append(f"「{title}」已记录")
    if not lines:
        lines.append("总结完了, 这次没有值得留下的新经验")
    return lines

# -*- coding: utf-8 -*-
"""event_push — 事件驱动推送 + 延迟量化(Quick 评审项5)。

旧监控靠轮询 ctl status/events。现进程内 EventBus: 事件产生
即同步推送订阅者(人话阶段随事件到达), 并记录 emit→推送完成
延迟, 给 P50/P95。跨进程 ctl 侧 follow_events 阻塞等待新事件
(文件尾随, 对调用方是推送语义, 不再 busy-poll 状态)。
兼容崩溃安全队列与取消杀进程树: 本模块只读事件流, 不改控制。
"""
from __future__ import annotations

import statistics
import threading
import time
from pathlib import Path


class EventBus:
    """进程内事件推送: subscribe(fn) 后 publish 同步送达并计时。"""

    def __init__(self):
        self._subs: list = []
        self._lock = threading.Lock()
        self._latencies_ms: list[float] = []

    def subscribe(self, fn):
        with self._lock:
            self._subs.append(fn)
        return fn

    def publish(self, event: dict) -> float:
        """推送给全部订阅者(单个订阅者失败不挡其他), 返回延迟 ms。"""
        start = time.perf_counter()
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(event)
            except Exception:
                pass
        ms = (time.perf_counter() - start) * 1000
        with self._lock:
            self._latencies_ms.append(ms)
            del self._latencies_ms[:-1000]
        return ms

    def latency_stats(self) -> dict:
        with self._lock:
            data = sorted(self._latencies_ms)
        if not data:
            return {"n": 0, "p50_ms": None, "p95_ms": None}
        def pct(p):
            idx = min(len(data) - 1, int(len(data) * p))
            return round(data[idx], 3)
        return {"n": len(data), "p50_ms": pct(0.50), "p95_ms": pct(0.95),
                "median_ms": round(statistics.median(data), 3)}


def follow_events(path, *, after_seq: int = 0, timeout_s: float = 30.0,
                  poll_s: float = 0.05) -> dict:
    """阻塞等事件流出现 seq>after_seq 的新事件(跨进程推送语义)。

    返回 {events, next_seq, timed_out}。调用方一次调用等一批,
    不再轮询 status 猜进展。"""
    from ..core.events import read_events
    deadline = time.monotonic() + max(0.1, float(timeout_s))
    while True:
        events = [e for e in read_events(Path(path), limit=500)
                  if int(e.get("seq") or 0) > after_seq]
        if events:
            return {"events": events,
                    "next_seq": max(int(e.get("seq") or 0) for e in events),
                    "timed_out": False}
        if time.monotonic() >= deadline:
            return {"events": [], "next_seq": after_seq, "timed_out": True}
        time.sleep(max(0.01, float(poll_s)))

# -*- coding: utf-8 -*-
"""freehand-rs 前三项迁移回归(2026-12-30):
1 路由成功率重排+熔断+日预算; 2 ctl 控制契约; 3 事件流标准化。"""
import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

from learning_harness.control import (ControlError, ControlQueue,
                                      exit_code_for)
from learning_harness.core import errors
from learning_harness.core.config import ProviderConfig
from learning_harness.core.events import (SCHEMA, JsonlEventSink,
                                          normalize_event, read_events)
from learning_harness.providers.openai_compatible_chat import \
    FailoverChatProvider
from learning_harness.providers.routing import RouteStats


def _cfg(pid, **kw):
    return ProviderConfig(id=pid, base_url="https://example.com/v1",
                          model_name="m", **kw)


class _Fake:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    async def chat(self, messages, overrides=None):
        self.calls += 1
        out = self.outcomes.pop(0) if self.outcomes else {"content": "ok"}
        if isinstance(out, Exception):
            raise out
        return out


def _failover(cfgs, fakes, stats):
    return FailoverChatProvider(
        cfgs, provider_factory=lambda pc: fakes[pc.id], route_stats=stats)


# ── 1 路由重排 ──
def test_demoted_channel_no_longer_first(tmp_path):
    stats = RouteStats(tmp_path / "route.json")
    for _ in range(4):
        stats.record("bad", False, "MODEL_EMPTY_RESPONSE")
    stats.record("bad", True)                    # 1/5=20% <40% 降级
    fakes = {"bad": _Fake([{"content": "bad"}]),
             "good": _Fake([{"content": "good"}])}
    p = _failover([_cfg("bad"), _cfg("good")], fakes, stats)
    out = asyncio.run(p.chat([{"role": "user", "content": "hi"}]))
    assert out["content"] == "good" and fakes["bad"].calls == 0
    assert p.last_used == "good"


def test_cold_start_keeps_config_order(tmp_path):
    stats = RouteStats(tmp_path / "route.json")
    stats.record("a", False, "MODEL_TIMEOUT")    # 样本不足不降级
    order, skipped = stats.order([_cfg("a"), _cfg("b")])
    assert order == [0, 1] and skipped == []


def test_circuit_breaker_skips_then_half_open_probe(tmp_path):
    now = [1000.0]
    stats = RouteStats(tmp_path / "route.json", cooldown_s=60,
                       clock=lambda: now[0])
    for _ in range(3):
        stats.record("a", False, "MODEL_RATE_LIMIT")
    order, skipped = stats.order([_cfg("a"), _cfg("b")])
    assert order == [1] and skipped[0]["reason"] == "circuit_open"
    # 全熔断: 放行最早到期者探活, 不卡死
    for _ in range(3):
        stats.record("b", False, "MODEL_RATE_LIMIT")
    order, _ = stats.order([_cfg("a"), _cfg("b")])
    assert len(order) == 1
    now[0] += 61                                  # 冷却过后恢复
    order, skipped = stats.order([_cfg("a"), _cfg("b")])
    assert set(order) == {0, 1}


def test_daily_budget_skips_and_all_over_budget_errors(tmp_path):
    stats = RouteStats(tmp_path / "route.json")
    stats.record("a", True)
    stats.record("a", True)
    order, skipped = stats.order([_cfg("a", daily_budget=2), _cfg("b")])
    assert order == [1] and skipped[0]["reason"] == "daily_budget"
    fakes = {"a": _Fake([])}
    p = _failover([_cfg("a", daily_budget=2)], fakes, stats)
    with pytest.raises(errors.HarnessError) as ei:
        asyncio.run(p.chat([{"role": "user", "content": "hi"}]))
    assert ei.value.code == "MODEL_QUOTA_EXHAUSTED"
    assert fakes["a"].calls == 0                  # 超预算不烧渠道


def test_daily_budget_resets_next_day(tmp_path):
    day = ["2026-12-30"]
    stats = RouteStats(tmp_path / "route.json", today=lambda: day[0])
    stats.record("a", True)
    day[0] = "2026-12-31"
    order, skipped = stats.order([_cfg("a", daily_budget=1)])
    assert order == [0] and skipped == []


def test_route_stats_persist_and_corrupt_tolerated(tmp_path):
    path = tmp_path / "route.json"
    RouteStats(path).record("a", False, "MODEL_TIMEOUT")
    again = RouteStats(path)
    assert again.snapshot(["a"])[0]["attempts"] == 1
    path.write_text("{坏了", encoding="utf-8")
    assert RouteStats(path).snapshot(["a"])[0]["attempts"] == 0


def test_failover_records_outcomes(tmp_path):
    stats = RouteStats(tmp_path / "route.json")
    fakes = {"a": _Fake([errors.MODEL_EMPTY_RESPONSE("空")]),
             "b": _Fake([{"content": "ok"}])}
    p = _failover([_cfg("a"), _cfg("b")], fakes, stats)
    asyncio.run(p.chat([{"role": "user", "content": "hi"}]))
    snap = {s["id"]: s for s in stats.snapshot(["a", "b"])}
    assert snap["a"]["failures"] == 1
    assert snap["a"]["last_code"] == "MODEL_EMPTY_RESPONSE"
    assert snap["b"]["successes"] == 1


# ── 3 事件标准化 ──
def test_normalize_event_schema_and_redaction():
    ev = normalize_event(
        "run1", "tool.proposed",
        {"tool": "shell.run",
         "args": {"command": "curl -H 'Authorization: Bearer sk-secret123456' x"},
         "api_key": "sk-abcdefgh12345678", "note": "x" * 500},
        seq=3)
    assert ev["schema"] == SCHEMA and ev["seq"] == 3
    assert ev["phase"] == "tool" and "正在运行命令" in ev["summary"]
    blob = json.dumps(ev, ensure_ascii=False)
    assert "sk-secret" not in blob and "sk-abcdefgh" not in blob
    assert ev["data"]["api_key"] == "***"
    assert len(ev["data"]["note"]) <= 301
    assert "args" not in ev["data"]               # 参数不整包外发


def test_normalize_failover_event_human_summary():
    ev = normalize_event("r", "model.failover",
                         {"from": "a", "to": "b", "code": "MODEL_RATE_LIMIT"})
    assert "被限速" in ev["summary"] and "b" in ev["summary"]


def test_jsonl_sink_roundtrip(tmp_path):
    path = tmp_path / "events.jsonl"
    sink = JsonlEventSink(path, run_id="r1")
    sink("run.started", {"goal": "做事"})
    sink("run.completed", {"reply": "好了"})
    rows = read_events(path)
    assert [r["type"] for r in rows] == ["run.started", "run.completed"]
    assert [r["seq"] for r in rows] == [1, 2]
    assert all(r["schema"] == SCHEMA for r in rows)


# ── 2 ctl 契约 ──
def test_ctl_submit_queue_crash_safe_and_orphan_not_rerun(tmp_path):
    q = ControlQueue(tmp_path)
    task = q.submit("做个事", spawn=False)
    assert task["status"] == "queued"
    # 模拟 worker 已启动后进程消失: 对账标记 interrupted, 绝不重跑
    q._update(task["id"], status="running", pid=999999,
              started_at="2026-12-30T00:00:00+00:00")
    got = ControlQueue(tmp_path).get(task["id"])
    assert got["status"] == "interrupted"
    assert exit_code_for(got["status"]) == 3


def test_ctl_corrupt_queue_fail_closed(tmp_path):
    (tmp_path / "ctl-queue.json").write_text("{坏", encoding="utf-8")
    with pytest.raises(ControlError):
        ControlQueue(tmp_path).list()


def test_ctl_cancel_terminal_noop_and_unknown_exit2(tmp_path):
    q = ControlQueue(tmp_path)
    task = q.submit("x", spawn=False)
    q.finish(task["id"], "done", {"status": "done", "reply": "ok"})
    out = q.cancel(task["id"])
    assert out["status"] == "done" and out["cancel_requested"] is False
    with pytest.raises(ControlError) as ei:
        q.get("ctl_nope")
    assert ei.value.exit_code == 2


def test_ctl_cancel_kills_process_tree(tmp_path):
    q = ControlQueue(tmp_path)
    task = q.submit("sleep", spawn=False)
    # 拉一个真子进程冒充 worker(带子孙进程), 取消须整棵杀掉
    code = ("import subprocess,sys,time;"
            "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
            "time.sleep(60)")
    kwargs = {} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen([sys.executable, "-c", code], **kwargs)
    try:
        q._update(task["id"], status="running", pid=proc.pid,
                  started_at="2026-12-30T00:00:00+00:00")
        started = time.monotonic()
        out = q.cancel(task["id"])
        assert out["status"] == "cancelled"
        proc.wait(timeout=5)
        assert time.monotonic() - started < 5    # 快速取消, 不等任务自己结束
    finally:
        if proc.poll() is None:
            proc.kill()


def test_ctl_cli_single_json_and_exit_codes(tmp_path):
    env = {**os.environ, "PYTHONPATH": "src"}
    cwd = os.path.join(os.path.dirname(__file__), "..", "..")
    p = subprocess.run(
        [sys.executable, "-m", "learning_harness.main", "ctl", "status",
         "ctl_missing", "--data-dir", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", cwd=cwd, env=env, timeout=30)
    assert p.returncode == 2
    obj = json.loads(p.stdout)                    # stdout 单个 JSON
    assert "error" in obj
    p = subprocess.run(
        [sys.executable, "-m", "learning_harness.main", "ctl", "list",
         "--data-dir", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", cwd=cwd, env=env, timeout=30)
    assert p.returncode == 0
    assert json.loads(p.stdout) == {"tasks": []}

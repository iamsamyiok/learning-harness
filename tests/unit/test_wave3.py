# -*- coding: utf-8 -*-
"""Wave3 测试: 裁剪保留骨架 / plan 工具 / 后台 shell 三件套。"""
import os
import time

import pytest

from learning_harness.tools import planning
from learning_harness.tools.workspace import ToolError
from learning_harness.tools.bgshell import run_bg, poll
from learning_harness.harness.orchestrator import Orchestrator
from learning_harness.core.config import HarnessConfig


def test_trim_keeps_skeleton():
    """B1: 裁剪时保留前 160 字符骨架而不是全丢。"""
    cfg = HarnessConfig(context_limit_tokens=200, reserved_output_tokens=50)
    o = Orchestrator(cfg, provider=None, registry=None, policy=None, on_event=lambda *a: None)
    long_result = "IMPORTANT-CONTEXT-" + ("x" * 2000)
    msgs = [{"role": "system", "content": "s"},
            {"role": "user", "content": "goal"},
            {"role": "user", "content": f"[tool result] {long_result}"},
            {"role": "assistant", "content": "done"}]
    o._fit_budget(msgs)
    assert "IMPORTANT-CONTEXT-" in msgs[2]["content"]     # 骨架保留
    assert "已压缩" in msgs[2]["content"]
    assert len(msgs[2]["content"]) < 300                  # 但确实被压缩了


def test_plan_write_and_mark():
    planning._PLAN["state"] = {"steps": [], "done": {}, "note": ""}
    out = planning.plan(".", {"steps": ["step one", "step two"]})
    assert "1. step one" in out and "· 2. step two" in out
    out = planning.plan(".", {"mark_done": 1})
    assert "✓ 1." in out and "· 2." in out
    out = planning.plan(".", {"mark_failed": 2, "note": "blocked"})
    assert "✗ 2." in out and "blocked" in out


def test_bg_shell_lifecycle(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    out = run_bg(str(tmp_path), {"command": "echo bg-ok", "subdir": "sub"})
    assert "已提交" in out
    jid = out.split("job=")[1].split()[0]
    # 输出文件出现在 sub/ 下(说明 cwd 钉住了)
    assert (tmp_path / ".lh-jobs" / jid).exists()   # jobs 目录钉在工作区根
    for _ in range(30):
        st = poll(str(tmp_path), {"job": jid, "tail": 500})
        if "已结束" in st:
            break
        time.sleep(0.3)
    assert "bg-ok" in st


def test_bg_poll_unknown_job(tmp_path):
    with pytest.raises(ToolError, match="job 不存在"):
        poll(str(tmp_path), {"job": "nope"})


def test_bg_poll_reports_finished_promptly(tmp_path):
    """已退出的后台任务应及时报已结束(僵尸进程不能误判运行中)。"""
    out = run_bg(str(tmp_path), {"command": "echo done-ok"})
    jid = out.split("job=")[1].split()[0]
    st = ""
    for _ in range(20):
        st = poll(str(tmp_path), {"job": jid, "tail": 500})
        if "已结束" in st:
            break
        time.sleep(0.2)
    assert "已结束" in st and "done-ok" in st


def test_bg_poll_survives_locked_log(tmp_path, monkeypatch):
    """Windows 回归: 后台进程开着 out.log 时读日志 sharing violation
    (PermissionError), poll 应重试/降级而不是崩。"""
    import builtins
    out = run_bg(str(tmp_path), {"command": "echo lock-ok"})
    jid = out.split("job=")[1].split()[0]
    real_open = builtins.open
    calls = {"n": 0}

    def flaky_open(path, *a, **k):
        if str(path).endswith("out.log") and calls["n"] < 2:
            calls["n"] += 1
            raise PermissionError("sharing violation")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", flaky_open)
    st = poll(str(tmp_path), {"job": jid, "tail": 500})  # 不崩即可
    assert "job=" in st

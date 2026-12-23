# -*- coding: utf-8 -*-
"""0.19.0 对标 Claude Code 核心: 终端 chat/会话恢复/git 工具/子 agent/MCP 管理/项目指令。"""
from __future__ import annotations

import subprocess

import pytest

from learning_harness.terminal import parse_slash, run_chat
from learning_harness.tools.git_tools import git_log, git_status
from learning_harness.tools.registry import ToolRegistry
from learning_harness.tools.workspace import ToolError


def test_parse_slash():
    assert parse_slash("/help") == ("help", "")
    assert parse_slash("/memory x") == ("memory", "x")
    assert parse_slash("普通任务") is None
    assert parse_slash("/") == ("help", "")


def test_registry_has_git_and_delegate():
    names = ToolRegistry(".").names()
    for n in ("git.status", "git.diff", "git.log", "agent.delegate"):
        assert n in names


def test_git_tools_on_real_repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@t.t"],
                   check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "t"],
                   check=True)
    (tmp_path / "a.txt").write_text("hi", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "init"],
                   check=True)
    assert "分支" in git_status(str(tmp_path), {})
    assert "init" in git_log(str(tmp_path), {"limit": 5})


def test_git_tools_non_repo_plain_error(tmp_path):
    with pytest.raises(ToolError, match="不是 git 仓库"):
        git_status(str(tmp_path), {})


def test_delegate_without_callback_plain_error():
    reg = ToolRegistry(".")
    fn = reg.get("agent.delegate")["fn"]
    with pytest.raises(ToolError, match="不可用"):
        fn(".", {"goal": "x", "_ctx": {}})


class _FakeSessions:
    def __init__(self):
        self.rows = []
        self.n = 0

    def create(self, title=""):
        self.n += 1
        row = {"id": f"s{self.n}", "title": title, "message_count": 0}
        self.rows.append(row)
        return row

    def get(self, sid):
        return next((r for r in self.rows if r["id"] == sid), None)

    def list(self, limit=50):
        return list(reversed(self.rows))[:limit]


class _FakeMemory:
    def list_items(self):
        return [{"status": "active", "title": "负数金额写括号"}]


class _FakeHarness:
    def __init__(self):
        self.sessions = _FakeSessions()
        self.memory = _FakeMemory()
        self.turns = []

    async def chat_turn(self, sid, text, confirm_fn=None, event_sink=None):
        self.turns.append((sid, text))
        return {"reply": f"答: {text}", "passed": True,
                "memory_used": [{"title": "负数金额写括号"}],
                "reflection": {"proposals": [{"status": "monitored"}]}}


def test_terminal_chat_slash_and_turn_and_resume():
    h = _FakeHarness()
    inputs = iter(["/help", "/memory", "做个报表", "/exit"])
    out = []
    sid = run_chat(h, input_fn=lambda _p: next(inputs), print_fn=out.append)
    text = "\n".join(out)
    assert "斜杠命令" in text and "负数金额写括号" in text
    assert "答: 做个报表" in text and "学到 1 条" in text
    assert h.turns == [(sid, "做个报表")]
    # --continue 恢复最近会话
    inputs2 = iter(["/exit"])
    out2 = []
    sid2 = run_chat(h, continue_latest=True,
                    input_fn=lambda _p: next(inputs2), print_fn=out2.append)
    assert sid2 == sid
    assert "接着上次的对话" in "\n".join(out2)


def test_project_instructions_loaded(tmp_path):
    from learning_harness.application.run_service import Harness
    (tmp_path / "AGENTS.md").write_text("报表负数写括号", encoding="utf-8")
    msg = Harness._project_instructions(str(tmp_path))
    assert msg and "报表负数写括号" in msg["content"]
    assert "不能覆盖系统规则" in msg["content"]
    assert Harness._project_instructions(str(tmp_path / "nope")) is None


def test_delegate_fn_runs_subrun_with_contract_check(tmp_path):
    """委派回调: 子运行带人话检查标准转确定性验收, 深度=1 防递归, 只回摘要。"""
    import asyncio as _aio
    from learning_harness.application.run_service import Harness
    from learning_harness.core.config import HarnessConfig

    cfg = HarnessConfig(workspace_root=str(tmp_path),
                        data_dir=str(tmp_path / "data"))
    h = Harness(cfg)
    seen = {}

    async def fake_execute(goal, acceptance, task_type, workspace=None,
                           delegate_depth=0):
        seen.update(goal=goal, acceptance=acceptance, depth=delegate_depth)
        return {"status": "done", "passed": True, "run_id": "run_sub",
                "reply": "子任务完成"}

    h.execute = fake_execute
    try:
        out = h._make_delegate_fn(str(tmp_path))(
            "创建 note.txt", "文件 note.txt 存在")
    finally:
        h.close()
    assert seen["depth"] == 1
    assert seen["acceptance"], "人话检查应转成确定性验收"
    assert "验收通过" in out and "子任务完成" in out

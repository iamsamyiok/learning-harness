# -*- coding: utf-8 -*-
"""0.14.0 内核升级: 多轮会话 / 文件工具备份 / 确认卡 / 学习融合 / 人话报错。"""
import asyncio
import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import (ScriptedProvider, final, first_ref, join_threads,
                      reflection_json, tool_call, wait_until)
from learning_harness.api.app import _public_out, create_app
from learning_harness.application.run_service import Harness
from learning_harness.providers.openai_compatible_chat import ChatProvider
from learning_harness.tools import workspace as ws_tools


@pytest.fixture(autouse=True)
def _logs_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_LOGS", str(tmp_path / "logs"))
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))


def make_harness(cfg, queue):
    calls = []

    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses = queue
        prov.calls = calls
        return prov

    return Harness(cfg, provider_factory=factory, data_dir=cfg.data_dir), calls


def _join(messages):
    return "\n".join(str(m.get("content", "")) for m in messages)


# ── 多轮会话 ──
async def test_session_multi_turn_context_and_persistence(cfg):
    queue = [final("好的, 记住了: 报表负数用括号"), final("已按括号格式处理")]
    h, calls = make_harness(cfg, queue)
    sess = h.sessions.create()
    out1 = await h.chat_turn(sess["id"], "以后报表负数用括号表示", learn=False)
    out2 = await h.chat_turn(sess["id"], "那 -5 怎么写?", learn=False)
    assert out1["reply"] and out2["reply"]
    # 第二轮模型看得到第一轮对话(不是一句话一句话)
    assert "报表负数用括号" in _join(calls[1])
    # 持久化: 新建 Harness 实例(模拟重启)仍能读到
    h2, _ = make_harness(cfg, [])
    msgs = h2.sessions.messages(sess["id"])
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert h2.sessions.list()[0]["title"]


async def test_session_rename_delete_and_compression(cfg):
    h, _ = make_harness(cfg, [])
    sess = h.sessions.create("旧标题")
    assert h.sessions.rename(sess["id"], "新标题")["title"] == "新标题"
    for i in range(16):
        h.sessions.add_message(sess["id"], "user", f"第{i}轮约定: 格式{i}")
        h.sessions.add_message(sess["id"], "assistant", f"好的{i}")
    ctx = h._session_context(sess["id"])
    assert len(ctx) <= 8                       # 摘要 + 最近 6 条
    assert "第0轮约定" in ctx[0]["content"]    # 旧约定进摘要不丢
    assert h.sessions.delete(sess["id"]) is True
    assert h.sessions.get(sess["id"]) is None


async def test_chat_file_task_learns_and_new_session_applies(cfg):
    """教惯例(验收通过进学习合同) → 新会话自动注入沿用。"""
    def refl(messages):
        return reflection_json(
            first_ref(_join(messages)), title="报表负数用括号",
            content="报表里负数金额用括号表示, 如 (980.5), 不用负号")
    queue = [tool_call("workspace.write_file", path="jan.md", content="利润 (980.5)"),
             final("一月报表写好了"), refl,
             tool_call("workspace.write_file", path="feb.md", content="利润 (77)"),
             final("二月报表写好了")]
    h, calls = make_harness(cfg, queue)
    s1 = h.sessions.create()
    out1 = await h.chat_turn(
        s1["id"], "写一月报表, 负数金额用括号表示",
        check_text="文件 jan.md 存在，里面包含「(980.5)」")
    assert out1["passed"] is True
    assert Path(cfg.resolved_workspace(), "jan.md").exists()
    s2 = h.sessions.create()
    out2 = await h.chat_turn(
        s2["id"], "写二月报表, 按公司报表惯例",
        check_text="文件 feb.md 存在，里面包含「(77)」", learn=False)
    assert out2["passed"] is True
    assert out2["memory_used"], "新会话应自动用上学到的惯例"
    assert "负数" in _join(calls[3])  # 记忆注入到了模型上下文


async def test_chat_failure_becomes_exam(cfg):
    queue = [final("写好了(其实没写)")]
    h, _ = make_harness(cfg, queue)
    sess = h.sessions.create()
    out = await h.chat_turn(sess["id"], "写文件 x.md",
                            check_text="文件 x.md 存在", learn=False)
    assert out["passed"] is False
    assert out.get("exam_id"), "失败应转成考题"


async def test_chat_dangerous_command_needs_confirm(cfg):
    seen = []
    queue = [tool_call("shell.run", command="echo hi"), final("命令跑完了")]
    # 0.14.1: 区内普通命令不弹确认
    h, _ = make_harness(cfg, queue)
    sess = h.sessions.create()
    out = await h.chat_turn(
        sess["id"], "跑一下 echo", learn=False,
        confirm_fn=lambda kind, detail: seen.append((kind, detail)) or True)
    assert seen == []
    assert "命令跑完了" in out["reply"]


# ── 文件工具 ──
def test_find_files_and_backup_rollback(tmp_path):
    ws = tmp_path / "ws"; ws.mkdir()
    (ws / "a.md").write_text("旧内容", encoding="utf-8")
    (ws / "b.txt").write_text("x", encoding="utf-8")
    backup = tmp_path / "versions"
    ctx = {"_ctx": {"backup_dir": str(backup)}}
    assert "a.md" in ws_tools.find_files(str(ws), {"pattern": "*.md"})
    out = ws_tools.write_file(str(ws), {"path": "a.md", "content": "新内容",
                                        "overwrite": True, **ctx})
    assert "已备份" in out
    saved = [p for p in backup.rglob("*") if p.is_file() and p.name != "origin.txt"]
    assert saved and saved[0].read_text(encoding="utf-8") == "旧内容"
    out2 = ws_tools.edit_file(str(ws), {"path": "a.md", "old_string": "新内容",
                                        "new_string": "改过", **ctx})
    assert "已备份" in out2


def test_path_traversal_blocked(tmp_path):
    with pytest.raises(ws_tools.ToolError):
        ws_tools.read_file(str(tmp_path), {"path": "../outside.txt"})


# ── 人话报错 / 内部代码不外露 ──
def test_classify_status_plain_chinese_no_english_detail():
    for status, server in [(401, "Invalid API key provided"),
                           (429, "Provider returned error: rate limited"),
                           (500, "Internal Server Error"),
                           (404, "model not found")]:
        msg = ChatProvider.classify_status(status, server).message_safe
        assert server not in msg
        assert "HTTP" not in msg
        assert any("\u4e00" <= ch <= "\u9fff" for ch in msg)


def test_public_out_strips_internal_codes():
    out = _public_out({"reflection": {"reason": "no_model_response",
                                      "reason_label": "模型没有给出回答"},
                       "error_code": "MODEL_EMPTY_RESPONSE",
                       "memory_skipped": {"low_relevance": 2}})
    assert "reason" not in out["reflection"]
    assert out["reflection"]["reason_label"]
    assert "error_code" not in out
    assert list(out["memory_skipped"]) == ["和这次任务关系不大"]


# ── API: 会话 + SSE ──
def test_api_sessions_sse_and_confirm_card(cfg):
    queue = [tool_call("shell.run", command="echo git push origin main"),  # 含对外发布触发词弹确认, echo 无害不真推
             final("命令执行完了")]
    calls = []

    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses = queue
        prov.calls = calls
        return prov

    app = create_app(cfg, provider_factory=factory, data_dir=cfg.data_dir)
    client = TestClient(app)
    sess = client.post("/api/sessions", json={"title": ""}).json()
    assert sess["id"]
    # 在线程里发消息, 主线程等确认卡出现后批准
    import threading
    result = {}

    def send():
        try:
            with client.stream("POST", f"/api/sessions/{sess['id']}/messages",
                               json={"text": "跑一下 echo", "learn": False}) as r:
                result["body"] = "".join(r.iter_text())
        except Exception as e:  # noqa: BLE001 线程异常不能静默丢失
            result["error"] = e

    t = threading.Thread(target=send, daemon=True)
    t.start()
    # 等确认卡出现(状态达成), Windows 慢机 10 秒窗口偶发不够
    cid = wait_until(
        lambda: (list(app.state.pending_confirms) or [None])[0],
        description="危险命令确认卡出现")
    r = client.post(f"/api/sessions/{sess['id']}/confirm",
                    json={"confirm_id": cid, "approved": True})
    assert r.json()["ok"] is True
    join_threads([t], description="SSE 发送线程")
    assert "error" not in result, result.get("error")
    assert "event: confirm" in result["body"]
    assert "命令执行完了" in result["body"]
    listed = client.get("/api/sessions").json()
    assert listed and listed[0]["id"] == sess["id"]
    renamed = client.patch(f"/api/sessions/{sess['id']}",
                           json={"title": "改名了"}).json()
    assert renamed["title"] == "改名了"
    assert client.request("DELETE", f"/api/sessions/{sess['id']}",
                          headers={"Content-Type": "application/json"},
                          content="{}").json()["deleted"] is True
    client.close()  # Windows: 不关 TestClient 会锁 DB/日志, tmp 清理偶发失败


def test_api_chat_sse_plain_reply(cfg):
    queue = [final("你好, 我在。")]
    calls = []

    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses = queue
        prov.calls = calls
        return prov

    app = create_app(cfg, provider_factory=factory, data_dir=cfg.data_dir)
    client = TestClient(app)
    sess = client.post("/api/sessions", json={}).json()
    with client.stream("POST", f"/api/sessions/{sess['id']}/messages",
                       json={"text": "你好", "learn": False}) as r:
        body = "".join(r.iter_text())
    assert "event: delta" in body and "event: done" in body
    assert "你好" in body
    assert "no_model_response" not in body and "error_code" not in body
    got = client.get(f"/api/sessions/{sess['id']}").json()
    assert len(got["messages"]) == 2
    client.close()


def test_classify_429_per_minute_quota_is_rate_limit_not_exhausted():
    # Gemini 免费档每分钟限额 429 带 quota 字样, 旧分类判额度耗尽不可重试
    err = ChatProvider.classify_status(
        429, "You exceeded your current quota, please check your plan. "
             "Please retry in 12.5s.")
    assert err.code == "MODEL_RATE_LIMIT"
    assert err.retryable
    err2 = ChatProvider.classify_status(429, "insufficient balance, quota exhausted")
    assert err2.code == "MODEL_QUOTA_EXHAUSTED"

# -*- coding: utf-8 -*-
"""响应可知性与速度(2026-12-21): 实时阶段人话/心跳/回复先行/快路径/分段取消。"""
import asyncio
import json
import time

from fastapi.testclient import TestClient

from conftest import ScriptedProvider, final, first_ref, reflection_json, tool_call
from learning_harness.api.app import create_app
from learning_harness.application.run_service import Harness
from learning_harness.harness.progress import (estimate_steps, humanize_event,
                                              is_greeting, is_simple_fast_path)
from learning_harness.tools.executor import ToolExecutor
from learning_harness.tools.registry import ToolRegistry
from learning_harness.tools.workspace import ToolError, ToolUncertain


def test_humanize_covers_long_waits():
    # 以前界面只映射 tool.proposed/memory, 等模型/检查/总结全是空白
    assert "思考" in humanize_event("model.requested", {"turn": 2})["text"]
    assert humanize_event("model.requested", {"turn": 2})["waiting_for"] == "模型回复"
    assert "找" in humanize_event("phase.retrieving", {})["text"]
    assert "检查" in humanize_event("phase.checking", {})["text"]
    assert "总结" in humanize_event("reflection.queued", {})["text"]
    assert "等你确认" in humanize_event(
        "approval.requested", {"tool": "shell.run", "args": {"command": "git push"}})["text"]
    assert humanize_event("run.owner", {"pid": 1}) is None
    assert humanize_event("model.delta", {"text": "{"}) is None


def test_humanize_tool_target_and_result_summary():
    s = humanize_event("tool.proposed", {"tool": "workspace.write_file",
                                         "args": {"path": "a.md", "content": "x" * 500}})
    assert s["text"] == "正在写文件: a.md"
    s = humanize_event("tool.execution_succeeded",
                       {"tool": "shell.run", "elapsed_ms": 1500,
                        "result_summary": "ok line\nsecond line " + "y" * 300})
    assert s["done"] and "命令跑完" in s["text"] and "1.5 秒" in s["text"]
    assert "second" not in s["text"] and len(s["text"]) < 140
    s = humanize_event("tool.execution_failed",
                       {"tool": "workspace.read_file", "result_summary": "不存在"})
    assert "没成功" in s["text"]


def test_fast_path_and_estimate():
    assert is_greeting("你好!") and is_greeting("谢谢")
    assert not is_greeting("你好, 帮我写文件")
    assert is_simple_fast_path("1+1等于几?")
    assert not is_simple_fast_path("帮我写 a.md")
    assert not is_simple_fast_path("1+1等于几?", has_acceptance=True)
    assert estimate_steps("你好") == 1
    assert estimate_steps("写代码示例并运行") >= 3


def _make(cfg, queue, delay=0.0):
    calls = []

    class Slow(ScriptedProvider):
        async def chat(self, messages, overrides=None):
            if delay:
                await asyncio.sleep(delay)
            return await super().chat(messages, overrides)

    def factory(provider_cfg):
        prov = Slow()
        prov.responses = queue
        prov.calls = calls
        return prov

    return Harness(cfg, provider_factory=factory, data_dir=cfg.data_dir), calls


async def test_reply_ready_before_reflection(cfg):
    """回复先行: 反思(额外模型调用)不挡回复展示。"""
    def refl(messages):
        return reflection_json(first_ref("\n".join(
            str(m.get("content", "")) for m in messages)))

    queue = [tool_call("workspace.write_file", path="a.md", content="利润 (5)"),
             final("写好了"), refl]
    h, _ = _make(cfg, queue, delay=0.2)
    events = []
    t0 = time.monotonic()
    out = await h.execute(
        "写 a.md", acceptance={"file_contains": {"path": "a.md", "text": "利润 (5)"}},
        event_sink=lambda et, p: events.append((time.monotonic() - t0, et, p)))
    ready = [t for t, et, _ in events if et == "reply.ready"]
    assert ready and ready[0] < time.monotonic() - t0 - 0.1  # 至少省一次反思调用
    assert [et for _, et, _ in events].index("reply.ready") < \
        [et for _, et, _ in events].index("reflection.completed")
    assert out["reply"] == "写好了"
    # 找经验阶段在检索完成之前就发, 不是等检索完才有动静
    kinds = [et for _, et, _ in events]
    assert kinds.index("phase.retrieving") < kinds.index("memory.retrieved")


async def test_greeting_skips_retrieval(cfg, monkeypatch):
    h, calls = _make(cfg, [final("你好!")])
    monkeypatch.setattr(h.retriever, "retrieve",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该检索")))
    sess = h.sessions.create()
    out = await h.chat_turn(sess["id"], "你好", learn=False)
    assert out["reply"] == "你好!" and out["memory_injected"] == []


async def test_cancel_during_model_wait_is_fast(cfg):
    h, _ = _make(cfg, [final("不该到达")], delay=30)
    sess = h.sessions.create()
    task = asyncio.ensure_future(h.chat_turn(sess["id"], "想一个问题", learn=False))
    await asyncio.sleep(0.3)
    t0 = time.monotonic()
    assert h.stop_session(sess["id"])
    out = await asyncio.wait_for(task, timeout=5)
    assert time.monotonic() - t0 < 2  # 不等 30s 模型延迟/120s 超时
    assert out["status"] == "cancelled"


def test_tool_cancel_segmented(cfg):
    ws = cfg.resolved_workspace()
    import os
    os.makedirs(ws, exist_ok=True)
    slow_ro = {"slow.ro": {"fn": lambda root, a: time.sleep(30) or "x",
                           "description": "slow", "args": {}, "risk": "low",
                           "side_effects": False, "approval": "never",
                           "idempotent": True}}
    ex = ToolExecutor(ToolRegistry(ws, extra_tools=slow_ro), timeout_s=60)
    t0 = time.monotonic()
    try:
        ex.execute("slow.ro", {}, cancel_check=lambda: True)
        raise AssertionError("应已停止")
    except ToolError as e:
        assert "已停止" in str(e)
    assert time.monotonic() - t0 < 2
    slow_rw = {"slow.rw": {**slow_ro["slow.ro"], "side_effects": True}}
    ex = ToolExecutor(ToolRegistry(ws, extra_tools=slow_rw), timeout_s=60)
    try:
        ex.execute("slow.rw", {}, cancel_check=lambda: True)
        raise AssertionError("应不确定")
    except ToolUncertain:
        pass  # 有副作用被停止 = uncertain, 绝不重放


def test_system_prompt_compact_tools(cfg):
    from conftest import make_orch
    orch, _, _ = make_orch(cfg, [])
    prompt = orch.system_prompt()
    assert "workspace.write_file(path:str*,content:str*" in prompt
    assert '"risk":' not in prompt.split("TOOLS\n", 1)[1]
    assert len(prompt) < 6200  # 旧版约 6920 字符(紧凑工具规格; 含联网/时间规则)
    # 基础提示缓存不每轮重拼; 只有末尾 CURRENT TIME 行每轮现取
    again = orch.system_prompt()
    assert again.split("\nCURRENT TIME:")[0] == prompt.split("\nCURRENT TIME:")[0]
    assert "CURRENT TIME:" in again


def test_sse_status_step_heartbeat_shape(cfg):
    queue = [tool_call("workspace.write_file", path="b.md", content="hi"),
             final("写好了")]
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
                       json={"text": "写 b.md", "learn": False}) as r:
        body = "".join(r.iter_text())
    client.close()
    assert "event: status" in body and "正在找以前的经验" in body
    assert "正在思考" in body and "正在写文件: b.md" in body
    assert "写好文件" in body and "检查" in body
    assert '"elapsed_ms"' in body and '"expected_steps"' in body
    assert '"steps_done"' in body and '"waiting_for"' in body
    # 回复只推一次(reply.ready 与 final 不重复 delta)
    assert body.count("写好了") >= 1
    deltas = [json.loads(line[6:])["text"] for line in body.splitlines()
              if line.startswith("data: ") and '"text"' in line]
    assert "".join(d for d in deltas if d == "写好了") == "写好了"

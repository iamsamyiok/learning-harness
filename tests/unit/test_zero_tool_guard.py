# -*- coding: utf-8 -*-
"""R6 零工具幻觉防御 + tool_used 验收标准(2026-12-14, 源自 ARK v4.1 tools=0 实测病)。

每条断言对应一个"做错了就会失败"的行为:
- 零工具宣称完成 + 要求文件产出 → 注入纠正重试, 恢复后产物真实存在
- 重试仍零工具 → 打 NO_TOOL_CALLS 标记, 验收不通过
- 纯问答(无验收/仅 output_* 验收)绝不触发, 免伤合法无工具任务
- tools_used 记录进结果; tool_used 验收可查"工具是否真的被调用过"
"""
from __future__ import annotations

from pathlib import Path

import pytest

from conftest import ScriptedProvider, final, make_orch, tool_call
from learning_harness.application.run_service import Harness
from learning_harness.evaluation.acceptance import AcceptanceCriteria


async def test_zero_tool_hallucination_recovers_after_nudge(cfg):
    """零工具宣称完成 → 纠正重试必须带上提示, 且恢复后产物真实存在。"""
    h = Harness(cfg)

    def respond_after_nudge(messages):
        joined = "\n".join(str(m.get("content", "")) for m in messages)
        assert "未调用任何工具" in joined  # 重试必须真的注入了纠正提示
        return tool_call("workspace.write_file", path="out.txt", content="hi")

    prov = ScriptedProvider([
        final("任务已完成(实际什么都没做)"),
        respond_after_nudge,
        final("已用工具写入"),
    ])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute(
        "创建 out.txt 内容 hi",
        {"file_exists": {"path": "out.txt"},
         "file_contains": {"path": "out.txt", "text": "hi"}},
        learn=False, use_memory=False)
    assert out.get("zero_tool_recovered") is True
    assert out["tool_calls"] == 1 and out["tools_used"] == ["workspace.write_file"]
    assert out["passed"] is True
    assert Path(cfg.resolved_workspace(), "out.txt").read_text(encoding="utf-8") == "hi"


async def test_zero_tool_still_zero_gets_flagged(cfg):
    """纠正后仍零工具 → NO_TOOL_CALLS 标记 + 验收不通过(不陪模型演戏)。"""
    h = Harness(cfg)
    prov = ScriptedProvider([final("我完成了"), final("我真的完成了")])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("创建 out.txt", {"file_exists": {"path": "out.txt"}},
                          learn=False, use_memory=False)
    assert out.get("zero_tool_flag") == "NO_TOOL_CALLS"
    assert "zero_tool_recovered" not in out
    assert out["tool_calls"] == 0 and out["passed"] is False


async def test_no_guard_without_acceptance(cfg):
    """无验收标准的纯问答: 一次模型调用, 绝不触发防御。"""
    h = Harness(cfg)
    prov = ScriptedProvider([final("递归就是函数调用自己")])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("解释一下递归", None, learn=False, use_memory=False)
    assert out["status"] == "done" and out["tool_calls"] == 0
    assert "zero_tool_flag" not in out and "zero_tool_recovered" not in out
    assert len(prov.calls) == 1


async def test_output_only_acceptance_skips_guard(cfg):
    """纯 output_* 验收(真·无需工具的问答): 不触发防御。"""
    h = Harness(cfg)
    prov = ScriptedProvider([final("斐波那契数列: 0 1 1 2 3 5")])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("说明斐波那契数列",
                          {"output_contains": {"text": "斐波那契"}},
                          learn=False, use_memory=False)
    assert out["passed"] is True and len(prov.calls) == 1


async def test_guard_can_be_disabled(cfg):
    cfg.zero_tool_retry = False
    h = Harness(cfg)
    prov = ScriptedProvider([final("完成")])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("创建 out.txt", {"file_exists": {"path": "out.txt"}},
                          learn=False, use_memory=False)
    assert "zero_tool_flag" not in out and len(prov.calls) == 1


async def test_tools_used_recorded_and_no_guard_for_normal_run(cfg):
    """正常用工具的任务: tools_used 进结果, 无防御事件。"""
    orch, log, ws = make_orch(cfg, [
        tool_call("workspace.write_file", path="a.txt", content="x"), final("ok")])
    out = await orch.run("write a.txt")
    assert out["tools_used"] == ["workspace.write_file"]
    assert not any(t == "run.zero_tool_guard" for t, _ in log)
    assert Path(ws, "a.txt").read_text(encoding="utf-8") == "x"


def test_tool_used_acceptance_criteria(tmp_path):
    """tool_used 验收: 查"工具是否真的被调用过", 含 min_calls。"""
    ws = str(tmp_path)
    a = AcceptanceCriteria({"tool_used": {"tool": "web.search"}})
    assert a.evaluate({"tools_used": ["web.search", "web.fetch"], "reply": "r"}, ws)["passed"] is True
    assert a.evaluate({"tools_used": [], "reply": "r"}, ws)["passed"] is False
    assert a.evaluate({"tools_used": ["shell.run"], "reply": "r"}, ws)["passed"] is False
    a2 = AcceptanceCriteria({"tool_used": {"tool": "web.search", "min_calls": 2}})
    assert a2.evaluate({"tools_used": ["web.search"], "reply": "r"}, ws)["passed"] is False
    assert a2.evaluate({"tools_used": ["web.search", "web.search"], "reply": "r"}, ws)["passed"] is True

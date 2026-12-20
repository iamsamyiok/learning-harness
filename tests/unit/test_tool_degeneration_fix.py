# -*- coding: utf-8 -*-
"""工具调用退化修复(2026-12-20 Ark 库存边界任务实测)。

模型推理正确, 却把同一 write_file JSON 混在解释文字里重复十几次:
严格解析整段拒绝 → 纠正仍退化 → 降级交差, 文件没写出, 单轮烧 35k token。
修复: 同名同参重复只执行第一个(熔断)、退化原文截断入上下文、
单次运行 token 上限、格式纠正两次、执行层退化带教训修复重试。
"""
from __future__ import annotations

import json
from pathlib import Path

from conftest import ScriptedProvider, final, make_orch, tool_call
from learning_harness.application.run_service import Harness
from learning_harness.harness.action_parser import parse_action

DEGENERATE = (
    "数量和温度保留负号。让我写报告。\n"
    + "\n".join(
        '再考虑一下格式。{"type": "tool_call", "name": "workspace.write_file", '
        '"arguments": {"path": "inventory_report.txt", '
        '"content": "widget | qty_change | -12 | temp_c | -5\\n"}, "reason": "write"}'
        for _ in range(12)))


def test_parse_salvages_repeated_same_tool_call():
    a, note = parse_action(DEGENERATE)
    assert a and a.kind == "tool_call" and a.name == "workspace.write_file"
    assert a.salvaged is True and a.repeats == 12


def test_parse_salvages_single_embedded_tool_call():
    a, _ = parse_action('好的, 现在写入。{"type":"tool_call","name":"workspace.write_file",'
                        '"arguments":{"path":"a.txt","content":"x"}} 完成后再说。')
    assert a and a.kind == "tool_call" and a.arguments["path"] == "a.txt"


def test_parse_still_rejects_distinct_multiple_actions():
    a, note = parse_action('{"type":"final","content":"a"} {"type":"final","content":"b"}')
    assert a is None and note


async def test_degenerate_reply_executes_once_and_writes_file(cfg):
    orch, log, ws = make_orch(cfg, [DEGENERATE, final("已写入库存报告")])
    out = await orch.run("写 inventory_report.txt")
    assert out["status"] == "done" and out["tool_calls"] == 1
    assert "-12" in Path(ws, "inventory_report.txt").read_text(encoding="utf-8")
    assert any(t == "action.repetition_circuit_breaker" for t, _ in log)
    # 退化原文不得整段回喂: 第二次模型调用的上下文里没有刷屏文本
    assert "再考虑一下格式" not in orch.provider.text(1)


async def test_run_token_budget_stops_run(cfg):
    cfg.max_run_tokens = 200  # ScriptedProvider 每轮 usage total=120
    orch, log, ws = make_orch(cfg, [tool_call("workspace.list_files", path="."),
                                    tool_call("workspace.list_files", path="."),
                                    tool_call("workspace.list_files", path="."),
                                    final("done")])
    out = await orch.run("list")
    assert out["status"] == "budget" and "max_run_tokens" in out["reply"]


async def test_repair_retry_recovers_from_parse_degeneration(cfg):
    h = Harness(cfg)
    garbage = "让我想想……这不是 JSON, 也没有工具调用。" * 5
    prov = ScriptedProvider([
        tool_call("workspace.list_files", path="."),
        garbage, garbage.replace("想想", "再想"), garbage.replace("想想", "又想"),
        tool_call("workspace.write_file", path="out.txt", content="-12"),
        final("已写入"),
    ])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("创建 out.txt 内容 -12",
                          {"file_exists": {"path": "out.txt"},
                           "file_contains": {"path": "out.txt", "text": "-12"}},
                          learn=False, use_memory=False)
    assert out.get("repair_recovered") is True
    assert out["passed"] is True
    assert Path(cfg.resolved_workspace(), "out.txt").read_text(encoding="utf-8") == "-12"
    # 修复重试必须带上失败教训
    assert any("失败教训" in m.get("content", "")
               for call in prov.calls for m in call)


async def test_repair_retry_fixes_boundary_content_error(cfg):
    """产物写出但边界用错(数量误用金额括号) → 带验收失败详情修复重试。"""
    h = Harness(cfg)
    prov = ScriptedProvider([
        tool_call("workspace.write_file", path="inv.txt", content="widget (12)"),
        final("已写入"),
        tool_call("workspace.edit", path="inv.txt", old_string="(12)", new_string="-12"),
        final("已修正"),
    ])
    h.provider_factory = lambda _ecfg: prov
    out = await h.execute("写 inv.txt, 数量 -12 保留负号",
                          {"file_contains": {"path": "inv.txt", "text": "-12"}},
                          learn=False, use_memory=False,
                          confirm_fn=lambda kind, q: True)
    assert out.get("repair_recovered") is True and out["passed"] is True
    assert any("验收未通过" in m.get("content", "")
               for call in prov.calls for m in call)

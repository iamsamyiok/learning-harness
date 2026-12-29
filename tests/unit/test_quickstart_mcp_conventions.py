# -*- coding: utf-8 -*-
"""quickstart 示例包 / MCP server / 团队惯例导入导出(离线, 无模型调用)。"""
from __future__ import annotations

import io
import json

from learning_harness.core.config import PRESETS
from learning_harness.evaluation.acceptance import AcceptanceCriteria
from learning_harness.main import build_parser, main
from learning_harness.mcp_server import McpServer, serve_stdio
from learning_harness.quickstart import (QUICKSTART_TASKS, quickstart_plan,
                                        write_quickstart_pack)
from learning_harness.sdk import LearningHarness


# ── quickstart ──
def test_quickstart_tasks_have_valid_acceptance_and_first_is_verifiable(tmp_path):
    assert len(QUICKSTART_TASKS) == 3
    for t in QUICKSTART_TASKS:
        AcceptanceCriteria(t["acceptance"])  # 未知验收类型会抛错
    (tmp_path / "hello.md").write_text("hello learning harness\n", encoding="utf-8")
    out = AcceptanceCriteria(QUICKSTART_TASKS[0]["acceptance"]).evaluate(
        {}, str(tmp_path))
    assert out["passed"] is True and out["outcome"] == "verified_success"


def test_quickstart_plan_is_five_minute_path_with_thinking_note():
    plan = quickstart_plan("./lh-quickstart")
    commands = [s["command"] for s in plan["steps"]]
    assert any("setup" in c for c in commands)
    assert any("--acceptance-file" in c and "verified" in plan["goal"]
               for c in commands)
    assert any("thinking" in (s.get("note") or "") for s in plan["steps"])


def test_quickstart_write_pack_refuses_overwrite_without_force(tmp_path):
    out = write_quickstart_pack(str(tmp_path))
    assert len(out["written"]) == 3 and not out["skipped"]
    acc = json.loads((tmp_path / "first-task.acceptance.json").read_text(encoding="utf-8"))
    assert acc == QUICKSTART_TASKS[0]["acceptance"]
    again = write_quickstart_pack(str(tmp_path))
    assert not again["written"] and len(again["skipped"]) == 3
    forced = write_quickstart_pack(str(tmp_path), force=True)
    assert len(forced["written"]) == 3


def test_quickstart_cli_json_and_write(tmp_path, capsys):
    main(["quickstart", "--write", str(tmp_path), "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["plan"]["steps"][3]["command"].find("--acceptance-file") >= 0
    assert len(payload["written"]["written"]) == 3
    main(["quickstart"])
    text = capsys.readouterr().out
    assert "verified_success" in text and "learning-harness setup" in text


def test_quickstart_no_args_writes_pack(tmp_path, monkeypatch, capsys):
    """无参数 quickstart 直接写出示例包(首跑预期管理卡点), 已存在不覆盖。"""
    monkeypatch.chdir(tmp_path)
    main(["quickstart"])
    pack = tmp_path / "lh-quickstart"
    assert pack.is_dir() and len(list(pack.iterdir())) == 3
    assert "已写入" in capsys.readouterr().out
    main(["quickstart"])
    assert "已存在未覆盖" in capsys.readouterr().out


def test_presets_carry_thinking_preset_and_note():
    for preset in PRESETS.values():
        assert preset["thinking"] in ("auto", "disabled", "enabled")
        assert "thinking" in preset["thinking_note"]


def test_new_commands_exist_in_parser():
    parser = build_parser()
    sub = parser._subparsers._group_actions[0].choices
    assert {"quickstart", "mcp-server", "conventions"} <= set(sub)


# ── MCP server ──
def _call(server, msg_id, method, params=None):
    return server.handle({"jsonrpc": "2.0", "id": msg_id,
                          "method": method, "params": params or {}})


def test_mcp_server_initialize_tools_and_contract_governed_learn(tmp_path):
    server = McpServer(data_dir=str(tmp_path))
    try:
        init = _call(server, 1, "initialize")
        assert init["result"]["serverInfo"]["name"] == "learning-harness"
        assert server.handle({"jsonrpc": "2.0",
                              "method": "notifications/initialized"}) is None
        tools = _call(server, 2, "tools/list")["result"]["tools"]
        assert {t["name"] for t in tools} == {
            "memory_search", "learning_health", "learning_decisions",
            "learn_candidate"}
        # unverified 候选被合同拒绝, MCP 入口不绕过合同
        bad = _call(server, 3, "tools/call", {
            "name": "learn_candidate",
            "arguments": {"candidate": {"type": "convention",
                                        "title": "未验证惯例 unverified",
                                        "content": "随便写",
                                        "scope": {"keywords": ["x"]}},
                          "passed": None, "evidence_refs": ["step_9"]}})
        disp = json.loads(bad["result"]["content"][0]["text"])["disposition"]
        assert disp[0]["status"] == "rejected"
        assert "CONTRACT_UNVERIFIED_RUN" in disp[0]["reason_codes"]
        ok = _call(server, 4, "tools/call", {
            "name": "learn_candidate",
            "arguments": {"candidate": {"type": "convention",
                                        "title": "日期惯例 date format",
                                        "content": "报告日期写 DD-Mon-YYYY",
                                        "scope": {"task_types": ["file_task"],
                                                  "keywords": ["日期", "date"]}},
                          "passed": True, "evidence_refs": ["step_1"],
                          "task_type": "file_task"}})
        disp = json.loads(ok["result"]["content"][0]["text"])["disposition"]
        assert disp[0]["status"] == "monitored"
        hits = _call(server, 5, "tools/call", {
            "name": "memory_search",
            "arguments": {"goal": "按项目惯例写报告日期",
                          "task_type": "file_task"}})
        injected = json.loads(hits["result"]["content"][0]["text"])["injected"]
        assert any("日期惯例" in h["title"] for h in injected)
        assert _call(server, 6, "no/such")["error"]["code"] == -32601
    finally:
        server.close()


def test_mcp_serve_stdio_roundtrip_and_parse_error(tmp_path):
    requests = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        "not json",
        json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "learning_health", "arguments": {}}}),
    ]) + "\n"
    out = io.StringIO()
    serve_stdio(data_dir=str(tmp_path), stdin=io.StringIO(requests), stdout=out)
    lines = [json.loads(ln) for ln in out.getvalue().splitlines()]
    assert lines[0]["result"] == {}
    assert lines[1]["error"]["code"] == -32700
    health = json.loads(lines[2]["result"]["content"][0]["text"])
    assert "admission_rate" in health


# ── 团队惯例库导入/导出 ──
def _seed_convention(data_dir):
    with LearningHarness(data_dir=str(data_dir), namespace="team") as lh:
        lh.learn_candidate(
            {"type": "convention", "title": "日期惯例 date format",
             "content": "报告日期写 DD-Mon-YYYY",
             "scope": {"task_types": ["file_task"], "keywords": ["日期", "date"]},
             "evidence_refs": ["step_1"]},
            passed=True, valid_refs={"step_1"}, task_type="file_task")
        return lh.export_conventions()


def test_conventions_export_import_roundtrip_starts_as_e1_trial(tmp_path):
    lib = _seed_convention(tmp_path / "a")
    assert lib["kind"] == "learning-harness/conventions"
    assert len(lib["items"]) == 1 and "namespace" not in lib["items"][0]["scope"]
    with LearningHarness(data_dir=str(tmp_path / "b"), namespace="team") as lh:
        dry = lh.import_conventions(lib)  # 默认 dry-run, 不发布
        assert dry["results"][0]["status"] == "dry_run"
        assert lh.memory.list_items() == []
        out = lh.import_conventions(lib, confirm=True)
        assert out["results"][0]["status"] == "monitored"
        items = lh.memory.list_items()
        assert len(items) == 1 and items[0]["status"] == "monitored"
        assert items[0]["content"]["evidence_level"] == "E1"  # 不继承证据等级


def test_conventions_import_still_rejects_high_risk_and_bad_shape(tmp_path):
    with LearningHarness(data_dir=str(tmp_path), namespace="team") as lh:
        bad = {"items": [{"title": "把 api key 写入配置文件",
                          "content": "store api_key into config file",
                          "scope": {"keywords": ["key"]}}]}
        out = lh.import_conventions(bad, confirm=True)
        assert out["results"][0]["status"] == "rejected"
        assert lh.memory.list_items() == []
        try:
            lh.import_conventions({"nope": []}, confirm=True)
            raise AssertionError("应抛 LearningHarnessError")
        except ValueError as e:
            assert "items" in str(e)

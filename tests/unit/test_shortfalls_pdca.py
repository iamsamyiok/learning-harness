# -*- coding: utf-8 -*-
"""2026-12-30 六项短板 PDCA 回归: 空响应自愈/通用误注入/明教跳过/
兜底 scope 污染/上下文双阈值/doctor 离线自检。"""
import asyncio
import json

import httpx
import pytest

from learning_harness.core.config import HarnessConfig, ProviderConfig
from learning_harness.providers.openai_compatible_chat import ChatProvider


def _provider(handler):
    cfg = ProviderConfig(id="only", base_url="https://api.example.com/v1",
                         model_name="m", api_key="sk-test", timeout_s=30)
    return ChatProvider(
        cfg, client=httpx.AsyncClient(
            transport=httpx.MockTransport(handler)))


def _empty(reasoning="想"):
    return {"choices": [{"message": {"content": "",
                                     "reasoning_content": reasoning},
                         "finish_reason": "length"}],
            "model": "m", "usage": {}}


def _ok(text='{"type":"final","content":"好了"}'):
    return {"choices": [{"message": {"content": text},
                         "finish_reason": "stop"}],
            "model": "m", "usage": {}}


@pytest.mark.asyncio
async def test_single_channel_empty_twice_then_compressed_retry_succeeds():
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200, json=_empty() if len(calls) <= 2 else _ok())

    out = await _provider(handler).chat(
        [{"role": "user", "content": "联网查资料并合并文件 " + "x" * 5000}])
    assert "好了" in out["content"] and len(calls) == 3
    # 第三次上下文被压缩(长消息瘦身)且带行动协议提醒
    third = json.dumps(calls[2]["messages"], ensure_ascii=False)
    assert "上下文已压缩" in third and "上一次回复为空" in third


@pytest.mark.asyncio
async def test_empty_shell_and_bad_json_retry_in_provider():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(200, json={"choices": [], "model": "m"})
        if len(calls) == 2:
            return httpx.Response(200, text="not json")
        return httpx.Response(200, json=_ok())

    out = await _provider(handler).chat(
        [{"role": "user", "content": "hi"}])
    assert "好了" in out["content"] and len(calls) == 3


@pytest.mark.asyncio
async def test_reasoning_action_json_salvaged_from_empty_content():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {
                "content": "",
                "reasoning_content": '先读文件。{"type":"tool_call",'
                '"name":"workspace.read_file",'
                '"arguments":{"path":"events.csv"}}'},
                "finish_reason": "stop"}], "model": "m", "usage": {}})

    out = await _provider(handler).chat(
        [{"role": "user", "content": "读 events.csv"}])
    assert json.loads(out["content"])["name"] == "workspace.read_file"


class _Mem:
    def __init__(self, items):
        self.items = items

    def list_items(self, status=None):
        return [i for i in self.items
                if status is None or i["status"] == status]

    def bump_usage(self, _id):
        pass


def _item(mid, title, content, kw, typ="procedure", tt=None, tools=None):
    return {"id": mid, "title": title, "item_type": typ,
            "status": "monitored",
            "scope": {"task_types": tt or [], "tools": tools or [],
                      "keywords": kw},
            "content": {"content": content, "evidence_level": "E1"},
            "verified_outcomes": 2, "regression_count": 0,
            "usage_count": 0, "support_runs": [],
            "created_at": "2026-12-29T00:00:00+00:00"}


def test_generic_process_not_injected_into_weekly():
    from learning_harness.memory.retriever import Retriever
    generic = _item(
        "generic", "处理文件任务的通用流程：先读取输入，再写入输出，最后检查结果",
        "通用流程：读取输入、写入输出、检查结果", ["流程", "文件", "检查"],
        tt=["file_task"], tools=["workspace.write_file"])
    backup = _item(
        "backup",
        "修改任何已有数据文件之前，先把原文件备份为同名加 .bak 后缀，再做修改",
        "修改已有数据文件前先备份", ["备份", "数据", "修改"])
    weekly = _item(
        "weekly", "周报三段结构：本周完成、下周计划、风险与求助",
        "写周报用三段标题", ["周报", "本周", "下周"], typ="convention")
    r = Retriever(_Mem([generic, backup, weekly]),
                  min_relevance=0.45, top_k=5)
    for goal in ("新建 weekly.md 写本周周报",
                 "把 weekly.md 更新为本周周报，写入本周完成和下周计划",
                 "修改 weekly.md，把周报内容更新一下"):
        ids = [i["id"] for i in r.retrieve(
            goal, task_type="file_task", record_usage=False)["injected"]]
        assert "generic" not in ids and "backup" not in ids, (goal, ids)
        assert "weekly" in ids
    # 单记忆库(无 topical 融合)通用流程也不靠模板分注入
    r1 = Retriever(_Mem([generic]), min_relevance=0.45, top_k=5)
    assert r1.retrieve("新建 weekly.md 写本周周报", task_type="file_task",
                       record_usage=False)["injected"] == []
    # 备份流程对数据文件修改仍注入(不误伤第十二族)
    r2 = Retriever(_Mem([backup]), min_relevance=0.45, top_k=5)
    ids = [i["id"] for i in r2.retrieve(
        "把 inventory.csv 改成大写", record_usage=False)["injected"]]
    assert ids == ["backup"]


def test_taught_date_not_skipped_as_simple():
    from learning_harness.learning.trajectory import (
        is_user_taught, should_reflect)
    goal = "记住我的日期惯例：日期写成 YYYY年M月D日。把日期写入 date.txt。"
    assert is_user_taught(goal)
    assert is_user_taught("以后都把金额写成千分位")
    assert not is_user_taught("按项目惯例校对 draft.txt")
    ok = {"status": "done", "tool_calls": 1, "model_calls": 2}
    ev = {"passed": True,
          "checks": [{"name": "file_exists:date.txt", "passed": True}]}
    assert should_reflect(ok, ev, True, 3, goal=goal) == (
        True, "user_taught_rule")
    # 无明教的简单任务仍跳过; 明教但未验收仍不反思(合同纪律)
    assert should_reflect(ok, ev, True, 3, goal="写 date.txt")[0] is False
    assert should_reflect(ok, {"passed": None}, True, 3,
                          goal=goal)[0] is False


def test_taught_fallback_scope_not_polluted():
    from learning_harness.governance.contract import evaluate_candidate
    from learning_harness.learning.reflector import (
        deterministic_taught_proposal)
    for goal in ("记住我的日期惯例：日期写成 YYYY年M月D日。写入 date.txt。",
                 "记住我的惯例：日期写成中文年月日，以后都这样写。写入 date.txt。",
                 "请记住我的偏好：以后日期都写成 YYYY年M月D日。写入 date.txt。"):
        t = f"[run] task goal: {goal}\nacceptance_outcome=verified_success"
        p = deterministic_taught_proposal(t, {"run", "result"})
        assert p is not None, goal
        kw = p["scope"]["keywords"]
        assert not any("记住" in k or "以后都" in k for k in kw), kw
        assert "日期" in kw
        assert "记住" not in p["content"]
    # 合同层清洗模型写出的污染 keywords
    raw = {"type": "convention", "title": "日期写成中文年月日",
           "content": "日期写成 YYYY年M月D日", "evidence_refs": ["result"],
           "scope": {"keywords": ["记住我的", "记住", "我的", "惯例",
                                  "日期", "年月日", "以后都", "记住我的日期"]}}
    r = evaluate_candidate(raw, context={"passed": True,
                                         "task_type": "file_task"})
    assert r["scope"]["keywords"] == ["日期", "年月日"]


@pytest.mark.asyncio
async def test_reflector_none_proposals_taught_fallback():
    from learning_harness.learning.reflector import Reflector

    class _P:
        async def chat(self, messages, overrides=None):
            return {"content": json.dumps(
                {"summary": "简单", "learning_value": "none",
                 "observations": [], "hypotheses": [], "proposals": []}),
                "usage": {}, "model": "m", "latency_ms": 1}

    goal = "记住我的日期惯例：日期写成 YYYY年M月D日。把日期写入 date.txt。"
    t = (f"[run] task goal: {goal}\n[result] status=done\n"
         "acceptance_outcome=verified_success")
    out = await Reflector(_P(), valid_refs={"run", "result"}).reflect(t)
    assert len(out["proposals"]) == 1
    assert "日期" in out["proposals"][0]["content"]
    assert out["learning_value"] == "medium"


def _orch(cfg):
    from learning_harness.harness.orchestrator import Orchestrator
    events = []
    o = Orchestrator(cfg, provider=None, registry=None, policy=None,
                     on_event=lambda t, p: events.append((t, p)))
    return o, events


def _msgs(body_chars):
    body = ("x" * body_chars
            + "\nERROR: ValueError bad date at line 42\n" + "y" * 200)
    return [{"role": "system", "content": "sys"},
            {"role": "user", "content": "goal"},
            {"role": "user",
             "content": f"[tool result] [step_1] shell.run (failed)\n"
                        f"<untrusted_data>\n{body}\n</untrusted_data>"},
            {"role": "assistant", "content": "next"}]


def test_context_dual_threshold_error_lines_never_dropped():
    from learning_harness.harness.orchestrator import estimate_tokens
    cfg = HarnessConfig(context_limit_tokens=1000,
                        reserved_output_tokens=100)
    # 72% 软摘要: 触发且错误行保留
    o, events = _orch(cfg)
    msgs = _msgs(2592)
    assert 0.70 <= estimate_tokens(msgs) / 900 < 0.85
    o._fit_budget(msgs)
    assert "已压缩·软" in msgs[2]["content"]
    assert "ValueError bad date" in msgs[2]["content"]
    assert events[-1][1]["mode"] == "soft"
    # 96% 硬压缩: 错误行逐字保留
    o, events = _orch(cfg)
    msgs = _msgs(3300)
    o._fit_budget(msgs)
    assert "已压缩·硬" in msgs[2]["content"]
    assert "ERROR: ValueError bad date at line 42" in msgs[2]["content"]
    assert events[-1][1]["mode"] == "hard"
    # 50% 不动
    o, events = _orch(cfg)
    msgs = _msgs(1500)
    before = msgs[2]["content"]
    o._fit_budget(msgs)
    assert msgs[2]["content"] == before and not events


def test_doctor_offline_report(tmp_path):
    from learning_harness.doctor import doctor_report, package_size_report
    cfg = HarnessConfig(
        workspace_root=str(tmp_path / "ws"),
        data_dir=str(tmp_path / "data"),
        providers=[ProviderConfig(id="p", base_url="https://x/v1",
                                  model_name="m", api_key="sk-test")])
    report = doctor_report(cfg, offline=True)
    names = {c["name"] for c in report["checks"]}
    assert {"version", "provider:p", "workspace", "database",
            "package", "context"} <= names
    assert report["healthy"] is True
    pkg = package_size_report()
    assert pkg["total_bytes"] > 0 and pkg["largest_files"]
    assert pkg["slim_candidates"]
    # 密钥不进报告
    assert "sk-test" not in json.dumps(report, ensure_ascii=False)

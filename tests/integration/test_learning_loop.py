# -*- coding: utf-8 -*-
"""主路径集成测试: 受控执行循环 + 学习闭环(运行→反思→合同试用发布→选择性注入→回滚) + 崩溃恢复。
每条断言都对应一个"做错了就会失败"的行为。"""
from __future__ import annotations

import json
import os
import re
import socket
from pathlib import Path

import pytest

from conftest import (ScriptedProvider, ask, final, first_ref, make_orch, reflection_json,
                      tool_call, types)
from learning_harness.application.run_service import Harness
from learning_harness.core import errors
from learning_harness.evaluation.metrics import learning_effectiveness_report


def _join(messages: list[dict]) -> str:
    return "\n".join(str(m.get("content", "")) for m in messages)


# ── 受控执行循环 ──
async def test_loop_runs_tools_then_final(cfg):
    orch, log, ws = make_orch(cfg, [tool_call("workspace.write_file", path="out.txt", content="hi"),
                                    tool_call("workspace.read_file", path="out.txt"), final("done: hi")])
    out = await orch.run("write out.txt then read it")
    assert out["status"] == "done" and out["reply"] == "done: hi"
    assert Path(ws, "out.txt").read_text(encoding="utf-8") == "hi"
    t = types(log)
    assert t.count("tool.execution_succeeded") == 2 and t.count("model.responded") == 3
    i = t.index
    assert i("tool.execution_intended") < i("tool.execution_started") < i("tool.execution_succeeded")
    assert "approval.requested" not in t            # 新建文件 + 读文件: 默认策略下无需审批
    # 工具结果以不可信数据的形式回给模型, 不与指令混在一起
    assert "<untrusted_data>" in _join(orch.provider.calls[1])


async def test_overwrite_in_workspace_trusted_no_approval(cfg):
    ws = Path(cfg.resolved_workspace())
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("old", encoding="utf-8")
    answers = iter([False])
    orch, log, _ = make_orch(cfg, [tool_call("workspace.write_file", path="a.txt", content="new",
                                             overwrite=True), final("ok")],
                             confirm_fn=lambda kind, q: next(answers) if kind == "approval" else None)
    out = await orch.run("overwrite a.txt")
    # 0.14.1 信任区: 工作文件夹内覆盖默认放行, 不弹确认(改前备份)
    assert (ws / "a.txt").read_text(encoding="utf-8") == "new"
    assert "approval.requested" not in types(log)
    assert out["tool_calls"] == 1


async def test_turn_budget_stops_an_endless_loop(cfg):
    cfg.max_turns = 3
    orch, log, _ = make_orch(cfg, [tool_call("calculator", expression="1+1")] * 50)   # 模型永远不停
    out = await orch.run("loop forever")
    assert out["status"] == "budget"
    assert types(log).count("model.responded") <= 3


async def test_ask_user_pauses_and_resume_continues(cfg):
    orch, log, _ = make_orch(cfg, [ask("which file?"),
                                   tool_call("workspace.write_file", path="b.txt", content="B"),
                                   final("wrote b.txt")],
                             confirm_fn=lambda kind, q: None)       # 没人回答 → 挂起
    snap: dict = {}
    orch.on_messages = lambda m: snap.update(m=m)
    out = await orch.run("create a file")
    assert out["status"] == "waiting_user" and "which file" in out["question"]
    assert not Path(cfg.resolved_workspace(), "b.txt").exists()        # 挂起后没有偷偷继续执行
    out2 = await orch.resume(snap["m"], "b.txt")
    assert out2["status"] == "done"
    assert Path(cfg.resolved_workspace(), "b.txt").read_text(encoding="utf-8") == "B"
    assert "b.txt" in _join(orch.provider.calls[1])                  # 你的回答确实传给了模型


async def test_bad_output_is_corrected_once_then_fails_closed(cfg):
    orch, log, _ = make_orch(cfg, ["not json at all", final("recovered")])
    out = await orch.run("x")
    assert out["status"] == "done" and out["reply"] == "recovered"
    assert types(log).count("action.rejected") == 1
    assert len(orch.provider.calls[1]) == len(orch.provider.calls[0]) + 2   # 原样保留坏输出 + 一条纠正请求
    assert "JSON" in orch.provider.calls[1][-1]["content"]
    orch2, log2, _ = make_orch(cfg, ["bad", "still bad", "bad again", final("never reached")])
    out2 = await orch2.run("x")
    # W2 + 2026-12-20: 格式纠正两次后仍失败 → 降级为纯文本回复并打 parse_degraded 标记
    assert out2["status"] == "done" and "bad again" in out2["reply"]
    assert out2.get("parse_degraded") is True
    assert types(log2).count("action.rejected") == 2
    assert "action.parse_degraded" in types(log2)
    assert len(orch2.provider.calls) == 3                                    # 两次纠正后降级


# ── 学习闭环 ──
def make_harness(cfg, queue: list):
    calls: list[list[dict]] = []

    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses = queue          # 执行与反思共用同一队列, 按真实调用顺序消费
        prov.calls = calls
        return prov

    return Harness(cfg, provider_factory=factory, data_dir=cfg.data_dir), calls


def refl(title="写入前先确认目录结构", content="写入文件前先用 workspace.list_files 确认目录结构",
         level="E1", ref=None):
    def build(messages):
        return reflection_json(ref or first_ref(_join(messages)), title=title, content=content,
                               evidence_level=level)
    return build


async def test_learning_loop_end_to_end(cfg):
    queue = [tool_call("workspace.write_file", path="notes.md", content="x"),
             tool_call("workspace.read_file", path="notes.md"), final("written notes.md"),
             refl(level="E4")]            # 模型自吹 E4 —— 单次运行最多只能记 E1
    h, calls = make_harness(cfg, queue)
    try:
        r1 = await h.execute("create notes.md", acceptance={"file_exists": {"path": "notes.md"}},
                             task_type="file_task")
        assert r1["status"] == "done" and r1["passed"] is True
        assert r1["outcome"] == "verified_success"                    # 由验收标准判定, 不是模型自述
        assert r1["memory_injected"] == []                            # 第一次运行: 记忆库是空的
        assert r1["reflection"]["triggered"] is True
        props = h.proposals.list()
        assert len(props) == 1 and props[0]["status"] == "approved"    # 合同自动发布, 无待审队列
        assert props[0]["payload"]["evidence_level"] == "E1"           # 模型自吹 E4 被压到 E1
        assert props[0]["validation"]["contract"]["reason_codes"] == ["CONTRACT_OK"]
        items = h.memory.list_items()
        assert len(items) == 1 and items[0]["status"] == "monitored"   # 试用期, 不是正式 active
        mid = items[0]["id"]
        pid = props[0]["id"]
        assert h.governance.approve(pid)["idempotent"] is True         # 重复发布幂等
        assert len(h.memory.list_items()) == 1

        queue += [final("done again")]
        r2 = await h.execute("create notes2.md", acceptance={"output_contains": {"text": "done again"}},
                             task_type="file_task", learn=False)
        assert r2["memory_injected"] == [mid]
        seen = next(c for c in calls if "create notes2.md" in _join(c))
        assert "<untrusted_memory>" in _join(seen) and "确认目录结构" in _join(seen)
        row = h.memory.list_items()[0]
        assert row["usage_count"] == 1 and row["verified_outcomes"] == 1   # "注入过"与"注入后通过"分别计数

        queue += [final("unrelated")]
        r_other = await h.execute("unrelated job", task_type="data_analysis", learn=False)
        assert r_other["memory_injected"] == []                        # 适用范围之外的任务不注入

        h.governance.rollback_memory(mid, "后来发现是错的")
        assert h.memory.list_items()[0]["status"] == "rolled_back"
        queue += [final("third")]
        r3 = await h.execute("third task", task_type="file_task", learn=False)
        assert r3["memory_injected"] == []                             # 回滚后不再注入
    finally:
        h.close()


async def test_freeze_memory_keeps_benchmark_repeats_comparable(cfg):
    """配对 benchmark 冻结: 注入照常, 但 usage/outcome/生命周期不中途变化。

    回归背景: learn=False 只关反思, 试用记忆在配对阶段仍会被计数、晋级
    甚至耗尽上限退役, 后面的重复运行注入 0 条 —— 违反预注册协议
    「配对阶段记忆不中途变化」, 且会把实验自身污染误读为检索失败。
    """
    cfg.contract_trial_max_injections = 1   # 上限压到 1: 不冻结的话第二次就该被耗尽
    queue = [tool_call("workspace.write_file", path="notes.md", content="x"),
             tool_call("workspace.read_file", path="notes.md"), final("written notes.md"),
             refl()]
    h, _ = make_harness(cfg, queue)
    try:
        r1 = await h.execute("create notes.md", acceptance={"file_exists": {"path": "notes.md"}},
                             task_type="file_task")
        assert r1["passed"] is True
        mid = h.memory.list_items()[0]["id"]
        for i in range(3):                  # 超过试用上限的重复运行仍应注入同一条
            queue += [final(f"done {i}")]
            r = await h.execute(f"create notes{i}.md",
                                acceptance={"output_contains": {"text": f"done {i}"}},
                                task_type="file_task", learn=False, freeze_memory=True)
            assert r["memory_injected"] == [mid] and r["contract_actions"] == []
        row = h.memory.list_items()[0]
        assert row["status"] == "monitored"                 # 没被晋级/退役
        assert (row["usage_count"] or 0) == 0               # 没累加注入计数
        assert (row["verified_outcomes"] or 0) == 0         # 没累加 outcome
        # 解冻后恢复正常计数与生命周期
        queue += [final("done again")]
        r = await h.execute("create notes9.md",
                            acceptance={"output_contains": {"text": "done again"}},
                            task_type="file_task", learn=False)
        assert r["memory_injected"] == [mid]
        row = h.memory.list_items()[0]
        assert row["usage_count"] == 1 and row["verified_outcomes"] == 1
    finally:
        h.close()


async def test_forged_evidence_never_reaches_memory(cfg):
    queue = [final("nothing really happened"), refl(ref="step_999")]
    h, _ = make_harness(cfg, queue)
    try:
        # 验收明确失败才反思(0.15.2: 未验证不反思, 合同全拒纯浪费)
        r = await h.execute("do nothing",
                            acceptance={"output_contains": {"text": "never appears"}})
        outcomes = r["reflection"]["proposals"]
        assert outcomes and outcomes[0]["status"] == "validation_failed"
        assert "step_999" in " ".join(outcomes[0]["problems"])
        assert h.memory.list_items() == []
    finally:
        h.close()


async def test_single_step_success_is_not_reflected(cfg):
    h, calls = make_harness(cfg, [final("just an answer")])
    try:
        r = await h.execute("say hi", acceptance={"output_contains": {"text": "just an answer"}})
        assert r["reflection"]["triggered"] is False
        assert "low_value" in r["reflection"]["reason"]
        assert len(calls) == 1                                         # 没有为反思多花一次模型调用
    finally:
        h.close()


async def test_single_step_verified_artifact_is_reflected(cfg):
    """单步写文件 + file_contains 验收通过 → 反思(回归: 惯例种子 11/12 曾被跳过)。"""
    queue = [tool_call("workspace.write_file", path="d.txt", content="17-Dec-2026"),
             final("written d.txt"),
             refl(title="日期写 DD-Mon-YYYY", content="报告日期一律写 DD-Mon-YYYY 格式")]
    h, _ = make_harness(cfg, queue)
    try:
        r = await h.execute("把日期按项目惯例写入 d.txt",
                            acceptance={"file_contains": {"path": "d.txt", "text": "17-Dec-2026"}},
                            task_type="file_task")
        assert r["passed"] is True and r["reflection"]["triggered"] is True
        assert r["reflection"]["reason"] == "verified_artifact_content"
        assert h.memory.list_items()[0]["status"] == "monitored"
    finally:
        h.close()


async def test_real_model_style_call_refs_are_accepted(cfg):
    """真实模型按轨迹原样引用 "call <id>" —— 曾因校验集合里存的是裸编号, 正确引用被全部判成伪造。"""
    seen: list = []

    def refl(messages):
        seen.append(messages)
        text = _join(messages)
        call_id = re.search(r"\[call ([0-9a-f]+)\]", text).group(1)
        return json.dumps({
            "summary": "s", "learning_value": "low",
            "observations": [{"claim": "write auto-creates parent dirs", "claim_type": "observed",
                              "evidence_refs": [f"call {call_id}"]}],
            "hypotheses": [],
            "proposals": [{"type": "rule", "title": "嵌套目录可直接写入", "content": "write_file 会自动创建父目录",
                           "scope": {"task_types": ["file_task"]}, "evidence_refs": [call_id],
                           "counterexamples": []}]}, ensure_ascii=False)

    queue = [tool_call("workspace.write_file", path="a/b.txt", content="x"),
             tool_call("workspace.read_file", path="a/b.txt"), final("done"), refl]
    h, _ = make_harness(cfg, queue)
    try:
        r = await h.execute("create a/b.txt", acceptance={"file_exists": {"path": "a/b.txt"}},
                            task_type="file_task")
        outcomes = r["reflection"]["proposals"]
        assert outcomes and outcomes[0]["status"] == "monitored"         # 合同自动进入试用期
        assert "[run] task_type: file_task" in _join(seen[0])            # 反思器知道本次任务的类型
    finally:
        h.close()


async def test_evidence_grade_rises_only_with_evidence(cfg):
    cfg.learning_mode = "review"  # 手动 promote 语义用旧模式隔离测试
    queue = [tool_call("workspace.write_file", path="n.md", content="x"),
             tool_call("workspace.read_file", path="n.md"), final("ok"), refl()]
    h, _ = make_harness(cfg, queue)
    try:
        await h.execute("create n.md", task_type="file_task")
        h.governance.approve(h.proposals.list()[0]["id"])
        mid = h.memory.list_items()[0]["id"]
        with pytest.raises(errors.HarnessError, match="3 个独立运行"):
            h.governance.promote_evidence(mid, "E2", {})                  # 没有重复支持: 升不了
        with pytest.raises(errors.HarnessError, match="experiment_id"):
            h.governance.promote_evidence(mid, "E3", {})                  # 没有对照实验: 升不了
        for i in range(3):
            h.memory.add_support(mid, f"run_{i}")
        h.governance.promote_evidence(mid, "E2", {})
        h.governance.promote_evidence(mid, "E3", {"experiment_id": "exp-42"})
        item = h.memory.get(mid)
        assert item["content"]["evidence_level"] == "E3"
        assert item["content"]["promotion"] == {"experiment_id": "exp-42"}
        assert len(h.memory.versions(mid)) >= 3                            # 每一次变更都有版本可查
        with pytest.raises(errors.HarnessError):
            h.governance.promote_evidence(mid, "E1", {})                  # 没有"口头降级"这种操作
    finally:
        h.close()


async def test_governance_lifecycle_reject_revoke_retire_rollback(cfg):
    cfg.learning_mode = "review"  # 手动 reject/revoke 语义用旧模式隔离测试
    queue = [tool_call("workspace.write_file", path="a.md", content="x"),
             tool_call("workspace.read_file", path="a.md"), final("ok"),
             refl(title="规则甲", content="甲内容"),
             tool_call("workspace.write_file", path="b.md", content="x"),
             tool_call("workspace.read_file", path="b.md"), final("ok"),
             refl(title="规则乙", content="乙内容")]
    h, _ = make_harness(cfg, queue)
    try:
        await h.execute("first", task_type="file_task")
        await h.execute("second", task_type="file_task")
        ids = {p["payload"]["title"]: p["id"] for p in h.proposals.list(status="pending_review")}
        assert set(ids) == {"规则甲", "规则乙"}

        h.governance.reject(ids["规则乙"], "不认同")
        with pytest.raises(errors.HarnessError, match="不可审批"):
            h.governance.approve(ids["规则乙"])                             # 被拒绝的候选不能事后批准
        assert h.memory.list_items() == []

        h.governance.approve(ids["规则甲"])
        mid = h.memory.list_items()[0]["id"]
        h.governance.retire_memory(mid, "先停用")
        assert h.memory.get(mid)["status"] == "deprecated"
        with pytest.raises(errors.HarnessError, match="不需要退役"):
            h.governance.retire_memory(mid)                                # 不能重复退役
        with pytest.raises(errors.HarnessError, match="不可回滚"):
            h.governance.rollback_memory(mid, "x")

        h.governance.revoke_proposal(ids["规则甲"], "批准错了")
        assert h.memory.get(mid)["status"] == "rolled_back"                # 撤销批准 → 立即停止注入
        assert h.proposals.get(ids["规则甲"])["status"] == "rolled_back"
        with pytest.raises(errors.HarnessError, match="只有已批准"):
            h.governance.revoke_proposal(ids["规则甲"])
        with pytest.raises(errors.HarnessError, match="不可回滚"):
            h.governance.rollback_memory(mid, "x")
    finally:
        h.close()


async def test_reproposed_rule_counts_as_support_not_a_new_memory(cfg):
    queue = [tool_call("workspace.write_file", path="a.md", content="x"),
             tool_call("workspace.read_file", path="a.md"), final("ok"),
             refl(title="规则甲", content="甲内容"),
             tool_call("workspace.write_file", path="b.md", content="x"),
             tool_call("workspace.read_file", path="b.md"), final("ok"),
             refl(title="规则甲", content="甲内容")]
    h, _ = make_harness(cfg, queue)
    try:
        r1 = await h.execute("first", task_type="file_task",
                             acceptance={"file_exists": {"path": "a.md"}})
        assert h.proposals.list()[0]["payload"]["run_id"] == r1["run_id"]   # 候选能追溯到来源运行
        assert h.memory.list_items()[0]["status"] == "monitored"            # 合同自动试用发布
        mid = h.memory.list_items()[0]["id"]
        r2 = await h.execute("second", task_type="file_task",
                             acceptance={"file_exists": {"path": "b.md"}})
        assert r2["reflection"]["proposals"][0]["status"] == "merged_support"
        assert h.memory.list_items()[0]["support_runs"] == [r2["run_id"]]   # 记为一次独立支持
        assert len(h.memory.list_items()) == 1                              # 而不是第二条重复记忆
    finally:
        h.close()


async def test_no_reflection_when_the_model_never_answered(cfg):
    h, calls = make_harness(cfg, [errors.MODEL_QUOTA_EXHAUSTED("HTTP 429 额度不足"), final("unused")])
    try:
        r = await h.execute("do something")
        assert r["status"] == "error" and r["error_code"] == "MODEL_QUOTA_EXHAUSTED"
        assert r["reflection"]["triggered"] is False and r["reflection"]["reason"] == "no_model_response"
        assert len(calls) == 1                                  # 额度错误不重试, 也不做反思
    finally:
        h.close()


# ── 崩溃恢复 / 数据管理 ──
async def test_crash_recovery_marks_interrupted_and_never_replays(cfg):
    h, _ = make_harness(cfg, [tool_call("workspace.write_file", path="c.txt", content="1"),
                              tool_call("workspace.read_file", path="c.txt"), final("x")])
    try:
        r = await h.execute("create c.txt")
        rid = r["run_id"]
        assert len(h.tool_calls.list_for_run(rid)) == 2 and len(h.model_calls.list_for_run(rid)) == 3
        # 伪造一次崩溃: 运行回到 running, 一个工具调用停在"执行中", 属主进程已不存在
        h.db.execute("UPDATE runs SET status='running' WHERE id=?", (rid,))
        h.db.execute("UPDATE tool_calls SET status='execution_started' WHERE run_id=?", (rid,))
        h.events.append(rid, "run.owner", {"pid": 2000000000, "host": socket.gethostname()})
        before = Path(cfg.resolved_workspace(), "c.txt").read_text(encoding="utf-8")
        out = h.recover()
        assert [x["run_id"] for x in out["recovered"]] == [rid]
        assert out["recovered"][0]["uncertain_tool_calls"] == 2
        assert h.runs.get(rid)["status"] == "interrupted"
        assert {c["status"] for c in h.tool_calls.list_for_run(rid)} == {"uncertain"}
        assert Path(cfg.resolved_workspace(), "c.txt").read_text(encoding="utf-8") == before   # 没有重放

        h.db.execute("UPDATE runs SET status='running' WHERE id=?", (rid,))
        h.events.append(rid, "run.owner", {"pid": os.getppid(), "host": socket.gethostname()})
        assert h.recover()["recovered"] == []                          # 属主进程还活着: 不碰
        assert h.runs.get(rid)["status"] == "running"
    finally:
        h.close()


async def test_backup_restore_replay_and_export_without_keys(cfg):
    h, _ = make_harness(cfg, [final("hello")])
    try:
        r1 = await h.execute("say hello")
        bk = h.backup()
        prov2 = ScriptedProvider([final("second")])
        h.provider_factory = lambda p: prov2
        r2 = await h.execute("say second")
        assert h.runs.get(r2["run_id"])["status"] == "succeeded"
        h.restore(bk["path"])
        assert not h.runs.get(r2["run_id"])                            # 回到备份时的状态
        assert h.runs.get(r1["run_id"])["status"] == "succeeded"

        steps = h.replay(r1["run_id"])["steps"]
        assert steps and any(s.get("event_type") == "evaluation.completed" for s in steps)

        h.export(r1["run_id"])
        exported = [p.read_text(encoding="utf-8", errors="replace")
                    for p in Path(cfg.data_dir, "exports").rglob("*") if p.is_file()]
        assert exported and all("test-key" not in t for t in exported)  # 导出物里绝不含密钥
    finally:
        h.close()


def test_effect_report_refuses_to_claim_learning_without_evidence():
    none_injected = [{"passed": True, "memory_injected": False}] * 12
    report = learning_effectiveness_report(none_injected, none_injected)
    assert report["verdict"].startswith("无法评估")                    # 候选组根本没注入记忆
    base = [{"passed": p, "memory_injected": False} for p in [True] * 6 + [False] * 6]
    with_mem = [{"passed": True, "memory_injected": True}] * 12
    small = learning_effectiveness_report(base[:3], with_mem[:3])
    assert small["verdict"].startswith("探索性")                       # 样本不足只能说"探索性"
    assert learning_effectiveness_report(base, with_mem)["verdict"].startswith("初步有效")
    worse = [{"passed": False, "memory_injected": True}] * 12
    assert learning_effectiveness_report(base, worse)["verdict"].startswith("退化")
    ceiling = [{"passed": True, "memory_injected": False}] * 12          # 两组都全过 = 任务太简单
    top = learning_effectiveness_report(ceiling, with_mem)
    assert top["verdict"].startswith("天花板") and "测不出记忆的作用" in top["verdict"]
    assert learning_effectiveness_report(
        ceiling, [{"passed": p, "memory_injected": True} for p in [True] * 6 + [False] * 6]
    )["verdict"].startswith("退化")                                   # 从天花板掉下来仍是退化
    noisy = [{"passed": p, "memory_injected": False} for p in [True] * 8 + [False] * 4]  # 67% → 75%: 未达 ±10%
    flat = learning_effectiveness_report(noisy, [{"passed": p, "memory_injected": True}
                                                 for p in [True] * 9 + [False] * 3])
    assert flat["verdict"].startswith("效果不确定")                   # 基线不在天花板时, 小变化仍叫"效果不确定"


async def test_no_model_response_does_not_burn_trial_injections(cfg):
    """模型没应答(限速/鉴权/断网)不烧试用注入额度: 记忆没被模型看见,
    不能 trial_exhausted 退役(2026-12-30 Kilo 鉴权失败实测烧光额度)。"""
    queue = [tool_call("workspace.write_file", path="notes.md", content="x"),
             tool_call("workspace.read_file", path="notes.md"),
             final("written notes.md"), refl()]
    h, _ = make_harness(cfg, queue)
    try:
        r1 = await h.execute("create notes.md",
                             acceptance={"file_exists": {"path": "notes.md"}},
                             task_type="file_task")
        assert r1["passed"] is True
        mid = h.memory.list_items()[0]["id"]
        queue += [errors.MODEL_AUTH_ERROR("鉴权失败")]
        r2 = await h.execute("create notes2.md", task_type="file_task",
                             learn=False)
        assert r2["memory_injected"] == [mid]       # 检索注入了
        row = h.memory.list_items()[0]
        assert (row["usage_count"] or 0) == 0       # 但模型没应答, 不计数
        assert row["status"] == "monitored"         # 没被耗尽退役
        queue += [final("done again")]
        r3 = await h.execute("create notes3.md",
                             acceptance={"output_contains": {"text": "done again"}},
                             task_type="file_task", learn=False)
        assert r3["memory_injected"] == [mid]
        assert h.memory.list_items()[0]["usage_count"] == 1  # 真应答才计数
    finally:
        h.close()

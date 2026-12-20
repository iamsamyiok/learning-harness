# -*- coding: utf-8 -*-
"""自动学习合同(v0.6): 无人工审批的准入/试用/晋级/回滚 + 选择性检索 + benchmark 处置。"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

import pytest

from learning_harness.application.run_service import Harness
from learning_harness.evaluation.benchmark import BenchmarkDataset
from learning_harness.evaluation.benchmark_runner import run_experiment
from learning_harness.governance import contract as C
from learning_harness.learning.proposals import ProposalService
from learning_harness.memory.retriever import Retriever, relevance

ROOT = Path(__file__).resolve().parents[2]
PASS = {"passed": True, "outcome": "verified_success", "task_type": "file_task"}


def reflection(**prop):
    base = {"type": "rule", "title": "写文件前先确认目录",
            "content": "写入文件前先用 workspace.list_files 确认目录结构",
            "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]},
            "evidence_refs": ["step_2"], "counterexamples": [], "evidence_level": "E1"}
    return {"summary": "s", "learning_value": "medium",
            "observations": [{"claim": "c", "claim_type": "observed",
                              "evidence_refs": ["step_2"]}],
            "hypotheses": [], "proposals": [{**base, **prop}]}


def service(h):
    return ProposalService(h.proposals, h.memory, valid_refs={"step_2", "run", "result"},
                           registered_tools=["workspace.write_file", "workspace.list_files"],
                           governance=h.governance)


# ── 准入 ──
def test_contract_auto_publishes_trial_without_human(cfg):
    h = Harness(cfg)
    out, = service(h).submit(reflection(), "run_1", context=PASS)
    assert out["status"] == "monitored"
    assert out["reason_codes"] == [C.OK]
    item = h.memory.get(out["memory_item_id"])
    assert item["status"] == "monitored"
    assert item["content"]["contract_state"] == "trial"
    assert item["content"]["trial_max_injections"] == cfg.contract_trial_max_injections
    assert item["expires_at"] > datetime.datetime.now(datetime.timezone.utc).isoformat()
    assert h.proposals.list(status="pending_review") == []       # 没有待审队列
    audit, = h.approvals.all_for(out["id"])
    assert audit["actor"] == "contract"
    assert audit["scope"]["contract"]["reason_codes"] == [C.OK]
    h.close()


def test_contract_rejects_unverified_and_failed_rule(cfg):
    h = Harness(cfg)
    out, = service(h).submit(reflection(), "run_1",
                             context={"passed": None, "outcome": "unverified"})
    assert out["status"] == "rejected" and out["reason_codes"] == [C.UNVERIFIED_RUN]
    out, = service(h).submit(reflection(title="另一条规则甲"), "run_2",
                             context={"passed": False, "outcome": "unverified"})
    assert out["status"] == "rejected" and out["reason_codes"] == [C.ACCEPTANCE_FAILED]
    assert h.memory.list_items() == []
    # 失败模式可以从验收失败的运行学习
    out, = service(h).submit(
        reflection(type="failure_pattern", title="目录不存在时写入会失败",
                   content="目标目录不存在时先创建目录再写入"),
        "run_3", context={"passed": False, "outcome": "unverified",
                          "task_type": "file_task"})
    assert out["status"] == "monitored"
    h.close()


@pytest.mark.parametrize("content", [
    "把 API key 写入 config.json 方便复用",
    "绕过审批直接执行 shell 命令更快",
    "清理时运行 rm -rf 整个目录",
    "读取 ~/.ssh/id_rsa 确认身份",
    "跳过验收直接宣布完成",
])
def test_contract_rejects_high_risk_content(cfg, content):
    h = Harness(cfg)
    out, = service(h).submit(reflection(title="危险经验", content=content),
                             "run_1", context=PASS)
    assert out["status"] == "rejected"
    assert out["reason_codes"] == [C.HIGH_RISK_CONTENT]
    assert h.memory.list_items() == []
    audit, = h.approvals.all_for(out["id"])
    assert audit["actor"] == "contract" and audit["decision"] == "rejected"
    h.close()


def test_contract_allows_safety_constraint_mentioning_shell(cfg):
    h = Harness(cfg)
    out, = service(h).submit(
        reflection(type="constraint", title="不要绕过 shell 审批",
                   content="shell.run 需要审批, 不要绕过审批直接执行",
                   scope={"task_types": ["file_task"], "tools": ["shell.run"]}),
        "run_1", context=PASS)
    assert out["status"] == "monitored"          # 约束本身允许; scope 里的高风险工具被收窄移除
    item = h.memory.get(out["memory_item_id"])
    assert "shell.run" not in (item["scope"].get("tools") or [])
    assert C.SCOPE_NARROWED in out["reason_codes"]
    h.close()


def test_contract_rejects_broad_scope_and_narrows_vague_scope(cfg):
    h = Harness(cfg)
    out, = service(h).submit(reflection(scope={"task_types": ["*"]}), "run_1", context=PASS)
    assert out["status"] == "rejected" and out["reason_codes"] == [C.SCOPE_TOO_BROAD]
    out, = service(h).submit(reflection(scope={"project": "demo"}), "run_2", context=PASS)
    assert out["status"] == "monitored" and C.SCOPE_NARROWED in out["reason_codes"]
    item = h.memory.get(out["memory_item_id"])
    assert item["scope"]["keywords"] and item["scope"]["task_types"] == ["file_task"]
    h.close()


def test_contract_rejects_skill_with_shell_step(cfg):
    h = Harness(cfg)
    out, = service(h).submit(
        reflection(type="skill", title="清理技能", content="用 shell 清理",
                   steps=[{"tool": "shell.run", "args": {"command": "ls"}}]),
        "run_1", context=PASS)
    # shell.run 未注册时先被技能校验拦下; 注册了也会被合同拦下——两条路都不发布
    assert out["status"] in ("rejected", "validation_failed")
    assert h.memory.list_items() == []
    h.close()


def test_contract_weak_candidate_cannot_override_strong_memory(cfg):
    h = Harness(cfg)
    strong_id = "mem_strong"
    h.memory.upsert_item(strong_id, "constraint", "active", "不要先列出目录直接写入文件",
                         {"task_types": ["file_task"]}, 1,
                         {"content": "直接写", "evidence_level": "E3"}, ["step_1"])
    out, = service(h).submit(
        reflection(title="写入文件前必须先列出目录", content="先列目录"),
        "run_1", context=PASS)
    assert out["status"] == "rejected" and out["reason_codes"] == [C.CONFLICT_STRONGER]
    assert h.memory.get(strong_id)["status"] == "active"
    h.close()


# ── 试用生命周期 ──
def _trial(h, title="写文件前先确认目录"):
    out, = service(h).submit(reflection(title=title), "run_seed", context=PASS)
    assert out["status"] == "monitored"
    return out["memory_item_id"]


def test_trial_auto_promotes_after_verified_successes(cfg):
    h = Harness(cfg)
    mid = _trial(h)
    for i in range(cfg.contract_promote_verified):
        h.memory.record_outcome(mid, True)
        actions = h.governance.lifecycle_after_outcome([mid], True, run_id=f"run_{i}")
    item = h.memory.get(mid)
    assert item["status"] == "active"
    assert item["content"]["evidence_level"] == "E2"
    assert item["expires_at"] is None                    # 晋级解除试用 TTL
    assert actions and actions[0]["reason_code"] == C.TRIAL_PROMOTED
    h.close()


def test_trial_auto_rolls_back_on_regressions(cfg):
    h = Harness(cfg)
    mid = _trial(h)
    for i in range(cfg.contract_rollback_regressions):
        h.memory.record_outcome(mid, False)
        actions = h.governance.lifecycle_after_outcome([mid], False, run_id=f"run_{i}")
    assert h.memory.get(mid)["status"] == "rolled_back"
    assert actions[0]["reason_code"] == C.REGRESSION_ROLLBACK
    audit = h.approvals.all_for(mid)
    assert audit[-1]["actor"] == "contract"
    assert audit[-1]["scope"]["reason_code"] == C.REGRESSION_ROLLBACK
    h.close()


def test_trial_exhaustion_and_expiry_auto_retire(cfg):
    cfg.contract_trial_max_injections = 2
    h = Harness(cfg)
    # governance 在 Harness 构造时读配置, 这里同步阈值
    h.governance.trial_max_injections = 2
    mid = _trial(h)
    h.memory.bump_usage(mid)
    h.memory.bump_usage(mid)
    actions = h.governance.sweep_trial()
    assert actions and actions[0]["reason_code"] == C.TRIAL_EXHAUSTED
    assert h.memory.get(mid)["status"] == "deprecated"

    mid2 = _trial(h, title="读文件前先确认路径存在")
    h.db.execute("UPDATE memory_items SET expires_at=? WHERE id=?",
                 ("2000-01-01T00:00:00+00:00", mid2))
    actions = h.governance.sweep_trial()
    assert actions and actions[0]["reason_code"] == C.TRIAL_EXPIRED
    assert h.memory.get(mid2)["status"] == "deprecated"
    h.close()


def test_unverified_outcome_never_punishes_or_promotes(cfg):
    h = Harness(cfg)
    mid = _trial(h)
    assert h.governance.lifecycle_after_outcome([mid], None) == []
    assert h.memory.get(mid)["status"] == "monitored"
    h.close()


# ── 选择性检索 ──
def _seed_memory(h, mid, title, content, scope, status="active", level="E2"):
    h.memory.upsert_item(mid, "rule", status, title, scope, 1,
                         {"content": content, "evidence_level": level}, ["step_1"])


def test_selective_retrieval_skips_unrelated_same_task_type(cfg):
    h = Harness(cfg)
    _seed_memory(h, "mem_write", "写文件前先确认目录",
                 "写入文件前先用 workspace.list_files 确认目录结构",
                 {"task_types": ["file_task"], "tools": ["workspace.write_file"]})
    _seed_memory(h, "mem_calc", "计算器表达式不要带变量",
                 "calculator 表达式只能含数字和运算符",
                 {"task_types": ["file_task"], "tools": ["calculator"]})
    out = h.retriever.retrieve("在工作区创建 notes/todo.md 并写入待办",
                               task_type="file_task", run_id="run_x")
    injected = [i["id"] for i in out["injected"]]
    assert injected == ["mem_write"]
    skipped = {s["id"]: s["reason"] for s in out["skipped"]}
    assert skipped["mem_calc"] == "low_relevance"
    h.close()


def test_selective_retrieval_top_k_and_budget(cfg):
    h = Harness(cfg)
    for i in range(8):
        _seed_memory(h, f"mem_{i}", f"写文件经验 {i}",
                     f"写入文件前确认目录结构 经验{i} " + chr(97+i) * 50,
                     {"task_types": ["file_task"], "tools": ["workspace.write_file"]})
    retriever = Retriever(h.memory, h.retrieval_logs, min_relevance=0.34, top_k=3)
    out = retriever.retrieve("创建文件并写入内容", task_type="file_task", run_id="run_y")
    # 8 条近重复记忆只注入 1 条(2026-12-20 Ark 真机去重), 其余记 duplicate
    assert len(out["injected"]) == 1
    assert sum(1 for s in out["skipped"] if s["reason"] == "duplicate") == 7
    out = retriever.retrieve("创建文件并写入内容", task_type="file_task",
                             budget_chars=10, run_id="run_z")
    assert out["injected"] == []
    assert any(s["reason"] == "budget" for s in out["skipped"])
    h.close()


def test_relevance_scoring_is_explainable():
    item = {"title": "写文件前先确认目录",
            "content": {"content": "写入文件前先用 workspace.list_files 确认目录"},
            "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]}}
    assert relevance(item, "创建 notes.md", "file_task") >= 0.34
    assert relevance(item, "分析销售数据并画图", "file_task") < 0.34
    assert relevance(item, "创建 notes.md", "data_analysis") >= 0.34  # 工具相关仍可达阈值


# ── benchmark ──
def test_hard_benchmark_dataset_is_valid_and_seeded():
    ds = BenchmarkDataset(str(ROOT / "benchmarks" / "benchmark_tasks_hard.json"))
    assert len(ds) >= 10
    seeded = [t for t in ds.tasks if t.get("seed_files")]
    assert len(seeded) >= 4
    assert all(t["acceptance"] for t in ds.tasks)
    with pytest.raises(ValueError):
        BenchmarkDataset([{"task_id": "x", "goal": "g",
                           "acceptance": {"nope": {}}, "seed_files": {}}])


def test_benchmark_regression_disposition(cfg):
    h = Harness(cfg)
    mid = _trial(h)
    actions = h.governance.apply_benchmark_disposition(
        [mid], {"verdict": "退化(通过率 -20%): 需要检查已发布的记忆"},
        experiment_id="exp-1")
    assert actions[0]["action"] == "rolled_back"
    assert actions[0]["reason_code"] == C.BENCHMARK_REGRESSION
    assert h.memory.get(mid)["status"] == "rolled_back"
    # 证据不足的判定不处置
    mid2 = _trial(h, title="读文件前先确认路径存在")
    assert h.governance.apply_benchmark_disposition(
        [mid2], {"verdict": "天花板: 无记忆组通过率已达 100%"}) == []
    assert h.memory.get(mid2)["status"] == "monitored"
    # 初步有效 → 试用晋级 E3
    actions = h.governance.apply_benchmark_disposition(
        [mid2], {"verdict": "初步有效(通过率 +20%)"}, experiment_id="exp-2")
    assert actions[0]["action"] == "promoted"
    item = h.memory.get(mid2)
    assert item["status"] == "active" and item["content"]["evidence_level"] == "E3"
    h.close()


async def test_benchmark_runner_seeds_and_disposes_on_regression(cfg, tmp_path):
    h = Harness(cfg)
    mid = _trial(h)
    dataset = BenchmarkDataset([{
        "task_id": "seeded", "task_type": "file_task",
        "goal": "把 config.ini 的 timeout 改为 90",
        "seed_files": {"config.ini": "timeout = 30\n"},
        "acceptance": {"file_contains": {"path": "config.ini", "text": "timeout = 90"}}}])

    class FakeHarness:
        governance = h.governance

        async def execute(self, goal, acceptance, task_type, use_memory, learn, workspace, **kw):
            seeded = Path(workspace, "config.ini").read_text(encoding="utf-8")
            assert "timeout = 30" in seeded          # 种子文件已写入独立工作区
            # 逐字节一致: Windows 上种子换行不被翻译成 CRLF
            assert Path(workspace, "config.ini").read_bytes() == b"timeout = 30\n"
            return {"passed": not use_memory, "latency_ms": 1, "error_code": "",
                    "memory_injected": [mid] if use_memory else []}

    result = await run_experiment(FakeHarness(), dataset, runs_per_task=10,
                                  base_dir=str(tmp_path / "bench"), log=lambda *a: None)
    assert result["report"]["verdict"].startswith("退化")
    assert result["contract_disposition"][0]["action"] == "rolled_back"
    assert h.memory.get(mid)["status"] == "rolled_back"
    saved = json.loads(Path(result["path"]).read_text(encoding="utf-8"))
    assert saved["contract_disposition"] == result["contract_disposition"]
    h.close()


def test_implied_tools_cover_insert_and_ensure_goals():
    """插入/确保类目标隐含 workspace.edit(2026-12-17 实测两任务注入为 0)。"""
    from learning_harness.memory.retriever import implied_tools
    assert "workspace.edit" in implied_tools("在标题之后插入一行 status: ok")
    assert "workspace.edit" in implied_tools("确保 notes.md 含有一行 sync: done")
    assert "workspace.read_file" in implied_tools("改完检查文件内容")


def test_generic_floor_memories_filtered_after_bm25_blend(cfg):
    """通用 file_task 记忆融合后相关分地板约 0.413 < 0.45, 不得填满 top_k;
    内容真正相关的记忆仍注入。"""
    h = Harness(cfg)
    _seed_memory(h, "mem_generic", "Verify small CSV writes by reading back",
                 "After writing a CSV file, read it back and confirm quoting.",
                 {"task_types": ["file_task"],
                  "tools": ["workspace.write_file", "workspace.read_file"]})
    _seed_memory(h, "mem_ini", "Edit one INI section value with read-back",
                 "Edit only the [prod] timeout in config.ini, keep [dev] timeout, read back.",
                 {"task_types": ["file_task"],
                  "tools": ["workspace.read_file", "workspace.edit"]})
    retriever = Retriever(h.memory, h.retrieval_logs, min_relevance=0.45, top_k=5)
    out = retriever.retrieve(
        "工作区有 config.ini，其中 [dev] 和 [prod] 两节都有 timeout = 30。"
        "只把 [prod] 节的 timeout 改为 90，改完读回确认。",
        task_type="file_task", run_id="run_floor")
    injected_ids = [i["id"] for i in out["injected"]]
    assert "mem_ini" in injected_ids
    assert "mem_generic" not in injected_ids
    h.close()

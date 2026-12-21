# -*- coding: utf-8 -*-
"""吸收批次 D 经验图(EXG/ExpeL 式, 借思想不借代码)。

节点 task/experience/skill, 边 supports/conflicts/supersedes/
caused_by/applies_to; 跨任务提取候选经合同准入; 一跳/两跳扩展注入;
脱敏、命名空间隔离、已失效不注入、证据边界(注入过≠因果)。
"""
from __future__ import annotations

import json
import sqlite3

from conftest import ScriptedProvider, final
from learning_harness.application.run_service import Harness
from learning_harness.governance import contract as C
from learning_harness.learning.experience_graph import (
    ExperienceGraph, node_id, parse_model_candidates)
from learning_harness.persistence.database import Database
from learning_harness.sdk import LearningHarness

TOOLS = ["workspace.write_file", "workspace.read_file"]


def _lh(tmp_path, namespace="default"):
    return LearningHarness(data_dir=str(tmp_path / "data"),
                           namespace=namespace, registered_tools=TOOLS)


def _convention(lh, title, content, keywords, run_id="run-1"):
    out, = lh.learn_candidate(
        {"type": "convention", "title": title, "content": content,
         "scope": {"keywords": keywords}, "evidence_refs": ["step_1"],
         "evidence_level": "E1"},
        passed=True, valid_refs={"step_1"}, run_id=run_id, goal=title)
    assert out["status"] == "monitored", out
    return out["memory_item_id"]


def _insert_run(lh, run_id, goal, passed):
    lh.db.execute(
        "INSERT INTO tasks(id, goal, created_at) VALUES(?,?,datetime('now'))",
        (f"task-{run_id}", goal))
    lh.db.execute(
        "INSERT INTO runs(id, task_id, status, started_at) "
        "VALUES(?,?,'succeeded',datetime('now'))",
        (run_id, f"task-{run_id}"))
    lh.db.execute(
        "INSERT INTO evaluations(id, run_id, evaluator_type, result_json) "
        "VALUES(?,?, 'deterministic', ?)",
        (f"ev-{run_id}", run_id, json.dumps({"passed": passed})))


def _direct_memory(lh, mid, title, content, keywords=None, status="active",
                   valid_until=None, item_type="convention"):
    lh.memory.upsert_item(
        mid, item_type, status, title,
        {"keywords": keywords or [], "namespace": lh.namespace},
        1, {"content": content, "evidence_level": "E2",
            "memory_type": "convention"}, ["step_1"],
        valid_until=valid_until)


# ── 建图: 节点与五种边 ────────────────────────────────────────────
def test_sync_builds_nodes_and_edges(tmp_path):
    lh = _lh(tmp_path)
    _insert_run(lh, "run-1", "金额报表任务", True)
    _insert_run(lh, "run-2", "金额汇总任务", False)
    m1 = _convention(lh, "金额负数用括号", "金额负数用括号表示保留两位小数",
                     ["金额"], run_id="run-1")
    m2 = _convention(lh, "金额千分位分隔", "金额整数部分用千分位逗号分隔",
                     ["金额"], run_id="run-2")
    # applies_to: m1 曾注入 run-2
    lh.db.execute(
        "INSERT INTO retrieval_logs(id, run_id, injected_ids_json) "
        "VALUES('rl-1', 'run-2', ?)", (json.dumps([m1]),))
    # supersedes: m2 取代一条旧记忆
    _direct_memory(lh, "mem-old", "旧金额规则", "金额用负号", ["金额"],
                   status="superseded")
    lh.memory.mark_superseded("mem-old", m2)
    # conflicts: 直接落两条极性相反的同主题记忆
    _direct_memory(lh, "mem-pos", "日期格式必须用斜杠", "日期必须用斜杠分隔年月日",
                   ["日期"])
    _direct_memory(lh, "mem-neg", "日期格式不要用斜杠",
                   "日期不要用斜杠分隔应该用横线", ["日期"])
    # skill 节点 + 演示记录
    skill_out, = lh.learn_skill_from_trajectory(
        title="写文件技能", goal="创建文件",
        tool_calls=[{"tool_name": "workspace.write_file",
                     "status": "succeeded"}],
        passed=True, valid_refs={"step_1"}, evidence_refs=["step_1"],
        task_type="file_task", run_id="run-1")
    graph = ExperienceGraph(lh.db, namespace=lh.namespace)
    report = graph.sync_from_db()
    assert report["nodes"]["task"] >= 2
    assert report["nodes"]["experience"] >= 3
    assert report["nodes"]["skill"] >= 1
    relations = {e["relation"] for e in graph.edges()}
    assert {"caused_by", "applies_to", "supersedes"} <= relations
    assert "conflicts" in relations
    # 任务结论只认确定性验收
    tasks = {n["ref_id"]: n for n in graph.nodes("task")}
    assert tasks["run-1"]["outcome"] == "verified_success"
    assert tasks["run-2"]["outcome"] == "acceptance_failed"
    # 幂等: 再同步不重复建边
    before = len(graph.edges())
    graph.sync_from_db()
    assert len(graph.edges()) == before
    lh.close()


def test_graph_namespace_isolation_and_redaction(tmp_path):
    lh = _lh(tmp_path)
    _convention(lh, "金额负数用括号", "金额负数用括号表示", ["金额"])
    other = ExperienceGraph(lh.db, namespace="other-project")
    other.sync_from_db()
    assert other.nodes("experience") == []
    graph = ExperienceGraph(lh.db, namespace=lh.namespace)
    nid = graph.upsert_node(
        "experience", "mem-secret", title="带密钥的摘要",
        summary="密钥 sk-1234567890abcdefghijklmnop 不要保存")
    stored = [n for n in graph.nodes() if n["id"] == nid][0]
    assert "sk-1234567890" not in stored["summary"]
    assert "[REDACTED]" in stored["summary"]
    # 非法关系/孤边拒绝
    assert graph.add_edge(nid, "gn-missing", "supports") is False
    assert graph.add_edge(nid, nid, "supports") is False
    assert graph.add_edge(nid, nid, "likes") is False
    lh.close()


def test_old_db_migration_creates_graph_tables(tmp_path):
    path = str(tmp_path / "old.db")
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, goal TEXT, "
                 "created_at TEXT)")
    conn.commit()
    conn.close()
    db = Database(path)
    tables = {r[0] for r in db.query(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"graph_nodes", "graph_edges"} <= tables
    db.close()


# ── 图检索: 一跳/两跳扩展 ─────────────────────────────────────────
def _chain_graph(tmp_path):
    lh = _lh(tmp_path)
    _direct_memory(lh, "mem-a", "金额负数括号规则", "金额负数用括号表示",
                   ["金额", "负数"])
    _direct_memory(lh, "mem-b", "关联经验乙", "乙经验独特标记内容", ["乙词"])
    _direct_memory(lh, "mem-c", "关联经验丙", "丙经验独特标记内容", ["丙词"])
    graph = ExperienceGraph(lh.db, namespace=lh.namespace)
    graph.sync_from_db()
    a = node_id("experience", "mem-a", lh.namespace)
    b = node_id("experience", "mem-b", lh.namespace)
    c = node_id("experience", "mem-c", lh.namespace)
    assert graph.add_edge(a, b, "supports")
    assert graph.add_edge(b, c, "supports")
    return lh, graph


def test_search_one_and_two_hop_expansion(tmp_path):
    lh, graph = _chain_graph(tmp_path)
    one = graph.search("处理金额负数格式", hops=1)
    ids_one = {e["memory_id"] for e in one["expanded"]}
    assert "mem-b" in ids_one and "mem-c" not in ids_one
    two = graph.search("处理金额负数格式", hops=2)
    by_id = {e["memory_id"]: e for e in two["expanded"]}
    assert by_id["mem-b"]["hop"] == 1
    assert by_id["mem-c"]["hop"] == 2
    # 已注入的排除, 不重复注入
    excluded = graph.search("处理金额负数格式", hops=2,
                            exclude_memory_ids={"mem-a", "mem-b"})
    assert {e["memory_id"] for e in excluded["expanded"]} == {"mem-c"}
    msg = ExperienceGraph.to_prompt_message(two["expanded"])
    assert "<untrusted_memory>" in msg["content"]
    lh.close()


def test_search_expired_and_conflicts_not_injected(tmp_path):
    lh, graph = _chain_graph(tmp_path)
    _direct_memory(lh, "mem-expired", "过期经验", "过期独特标记", ["过期词"],
                   valid_until="2020-01-01T00:00:00+00:00")
    _direct_memory(lh, "mem-conflict", "冲突经验", "冲突独特标记", ["冲突词"])
    graph.sync_from_db()
    a = node_id("experience", "mem-a", lh.namespace)
    graph.add_edge(a, node_id("experience", "mem-expired", lh.namespace),
                   "supports")
    graph.add_edge(a, node_id("experience", "mem-conflict", lh.namespace),
                   "conflicts")
    found = graph.search("处理金额负数格式", hops=2)
    ids = {e["memory_id"] for e in found["expanded"]}
    assert "mem-expired" not in ids
    assert "mem-conflict" not in ids
    lh.close()


# ── 跨任务提取 ────────────────────────────────────────────────────
def _cluster(tmp_path, verified_each=1):
    lh = _lh(tmp_path)
    _insert_run(lh, "run-1", "金额报表", True)
    _insert_run(lh, "run-2", "金额汇总", True)
    m1 = _convention(lh, "金额负数用括号", "金额负数用括号表示", ["金额"],
                     run_id="run-1")
    m2 = _convention(lh, "金额千分位", "金额用千分位逗号分隔", ["金额"],
                     run_id="run-2")
    for _ in range(verified_each):
        lh.memory.record_outcome(m1, True)
        lh.memory.record_outcome(m2, True)
    return lh, m1, m2


def test_extract_sufficient_cluster_publishes_via_contract(tmp_path):
    lh, m1, m2 = _cluster(tmp_path)
    results = lh.graph_extract()
    entry = [r for r in results
             if r["candidate"]["title"] == "跨任务经验: 金额"]
    assert entry and entry[0]["sufficient"] is True
    assert entry[0]["task_count"] >= 2
    assert entry[0]["reason_code"] == C.GRAPH_EXPERIENCE_EXTRACTED
    disposition = entry[0]["disposition"][0]
    assert disposition["status"] == "monitored"  # 合同试用, 非直接转正
    titles = [m["title"] for m in lh.memory.list_items()]
    assert "跨任务经验: 金额" in titles
    lh.close()


def test_extract_insufficient_evidence_preview_only(tmp_path):
    lh, m1, m2 = _cluster(tmp_path, verified_each=0)
    results = lh.graph_extract()
    entry = [r for r in results
             if r["candidate"]["title"] == "跨任务经验: 金额"][0]
    assert entry["sufficient"] is False
    assert entry["reason_code"] == C.GRAPH_INSUFFICIENT_EVIDENCE
    assert entry["disposition"] is None
    assert "跨任务经验: 金额" not in [m["title"]
                                      for m in lh.memory.list_items()]
    lh.close()


def test_extract_model_candidate_must_cite_real_members(tmp_path):
    lh, m1, m2 = _cluster(tmp_path)
    fake = {"candidates": [{"title": "编造经验", "content": "x",
                            "keywords": ["金额"],
                            "member_ids": ["gn-fake-1", "gn-fake-2"]}]}
    results = lh.graph_extract(model_suggestion=fake, publish=False)
    model_entries = [r for r in results if r["source"] == "model"]
    assert model_entries
    assert model_entries[0]["sufficient"] is False
    assert model_entries[0]["reason_code"] == C.GRAPH_EXPERIENCE_REJECTED
    assert parse_model_candidates('{"candidates": []}') == {"candidates": []}
    assert parse_model_candidates("没有 json") is None
    lh.close()


def test_sdk_graph_report_and_search(tmp_path):
    lh, m1, m2 = _cluster(tmp_path)
    report = lh.graph_report()
    assert report["nodes"]["task"] >= 2
    assert report["edges"]["caused_by"] >= 2
    found = lh.graph_search("金额负数怎么处理", hops=2)
    assert found["expanded"]
    lh.close()


# ── 真实运行注入 ──────────────────────────────────────────────────
async def test_run_injects_graph_expansion_and_freeze_skips(cfg):
    prov = ScriptedProvider([final("完成"), final("完成")])
    h = Harness(cfg, provider_factory=lambda p: prov, data_dir=cfg.data_dir)
    try:
        class _Wrap:
            namespace = "default"
            memory = h.memory
        _direct_memory(_Wrap(), "mem-a", "金额负数括号规则",
                       "金额负数用括号表示保留两位小数", ["金额", "负数"])
        _direct_memory(_Wrap(), "mem-b", "关联经验乙",
                       "乙经验独特标记: 汇总前先核对总数", ["乙词"])
        h.graph.sync_from_db()
        h.graph.add_edge(node_id("experience", "mem-a"),
                         node_id("experience", "mem-b"), "supports")
        out = await h.execute("处理金额负数格式报表",
                              {"output_contains": {"text": "完成"}},
                              learn=False)
        assert "mem-b" in out["graph_injected"]
        assert "乙经验独特标记" in prov.text(0)
        assert "experience graph" in prov.text(0)
        frozen = await h.execute("处理金额负数格式报表", {},
                                 learn=False, freeze_memory=True)
        assert frozen["graph_injected"] == []
    finally:
        h.close()


def test_api_graph_endpoints(tmp_path, cfg):
    from fastapi.testclient import TestClient
    from learning_harness.api.app import create_app
    app = create_app(cfg, data_dir=str(tmp_path / "data"))
    with TestClient(app) as client:
        report = client.get("/api/graph")
        assert report.status_code == 200
        assert "nodes" in report.json() and "edges" in report.json()
        found = client.get("/api/graph/search",
                           params={"goal": "金额", "hops": 2})
        assert found.status_code == 200 and "expanded" in found.json()
        extracted = client.post("/api/graph/extract",
                                json={"preview": True})
        assert extracted.status_code == 200
        assert "candidates" in extracted.json()

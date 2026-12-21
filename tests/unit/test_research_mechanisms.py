from learning_harness.learning.research_mechanisms import (
    Hindsight, atomic_note, gepa_credit, gepa_crossover, induce_workflow,
    link_notes, neighbor_evolution, pareto_frontier, playbook_apply,
    playbook_roles, stream_induce)


def test_playbook_delta_and_collapse_guard():
    pb = [{"id": str(i), "content": f"c{i}", "helpful": 0, "harmful": 0}
          for i in range(8)]
    deltas = [{"op": "remove", "id": str(i)} for i in range(8)]
    deltas += [{"op": "add", "content": "新条目"},
               {"op": "feedback", "id": "7", "helpful": True},
               {"op": "add", "content": "  "}]
    r = playbook_apply(pb, deltas)
    assert r["report"]["removed"] == 2  # 25% 上限防崩塌
    assert r["report"]["collapse_guard"] == 6
    assert r["report"]["added"] == 1 and r["report"]["rejected"] == 1
    assert len(pb) == 8  # 入参不改


def test_playbook_roles():
    r = playbook_roles({"steps": [
        {"lesson": "先查日志", "playbook_id": "a", "ok": True},
        {"playbook_id": "b", "ok": False}]})
    ops = [d["op"] for d in r["reflector_deltas"]]
    assert ops == ["add", "feedback", "feedback"]


def test_pareto_and_credit_and_crossover():
    cands = [{"_id": "a", "success": 0.9, "cost": 10, "steps": 5},
             {"_id": "b", "success": 0.8, "cost": 5, "steps": 3},
             {"_id": "c", "success": 0.7, "cost": 20, "steps": 9}]
    front = {c["_id"] for c in pareto_frontier(cands)}
    assert front == {"a", "b"}
    credit = gepa_credit([{"component": "x", "ok": True},
                          {"component": "y", "ok": False}])
    assert credit[0]["share"] == 0.5 and credit[1]["share"] == -0.5
    child = gepa_crossover({"_id": "a", "t": 0.4}, {"_id": "b", "t": 0.8},
                           {"t": (0.0, 0.5)})
    assert child["t"] == 0.5 and child["_parents"] == ["a", "b"]


def test_amem_notes_link_and_neighbor():
    n1 = atomic_note("报表 负数 金额 括号 惯例", "财务")
    n2 = atomic_note("报表 负数 金额 日期 格式", "财务")
    linked = link_notes([n1, n2])
    assert linked[0]["links"] and linked[1]["links"]
    cands = neighbor_evolution(n1, [n2])
    assert cands and cands[0]["auto_applied"] is False
    assert cands[0]["requires_contract"] is True


def test_hindsight_four_networks_belief_update():
    h = Hindsight()
    h.retain("world", "公司报表负数用括号")
    h.retain("experience", "二月报表通过验收")
    b = h.retain("belief", "括号惯例适用于金额", confidence=0.5)
    hits = h.recall("报表 负数")
    assert hits and hits[0]["network"] in ("world", "experience", "belief")
    updated = h.reflect_belief(b["id"], supports=True)
    assert updated["confidence"] > 0.5
    updated = h.reflect_belief(b["id"], supports=False, strength=2)
    assert updated["confidence"] < 0.5


def test_awm_workflow_slots_and_stream():
    traj = {"steps": [{"action": "发送报告给 a@b.com 金额 980.5",
                       "tool": "shell.run"}]}
    wf = induce_workflow(traj)
    assert "{slot_1}" in wf["steps"][0]["action"]
    assert wf["requires_contract"] is True
    flows = stream_induce([], traj)
    flows = stream_induce(flows, {"steps": [
        {"action": "发送报告给 c@d.com 金额 77", "tool": "shell.run"}]})
    assert len(flows) == 1 and flows[0]["support"] == 2

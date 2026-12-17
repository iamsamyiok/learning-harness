import asyncio
from pathlib import Path

import pytest
from conftest import final, make_orch, tool_call, types
from learning_harness.application.run_service import Harness
from learning_harness.core.config import HarnessConfig
from learning_harness.learning.proposals import ProposalService


def overwrite(cfg):
    orch, log, ws = make_orch(cfg, [tool_call("workspace.write_file", path="out.txt", content="new"),
                                    final("done")])
    path = Path(ws, "out.txt")
    path.write_text("old")
    orch.policy = Harness(cfg)._policy(orch.registry, ws)
    asyncio.run(orch.run("overwrite"))
    return path.read_text(), types(log)


def test_auto_approval(cfg):
    cfg.autonomy = "auto"
    text, events = overwrite(cfg)
    assert text == "new"
    assert events.count("approval.auto_approved") == 1


def test_review_default(cfg):
    assert cfg.autonomy == "review"
    with pytest.raises(ValueError):
        HarnessConfig(autonomy="automatic")
    text, events = overwrite(cfg)
    assert text == "old" and "approval.auto_approved" not in events
    assert "approval.decided" in events
    h = Harness(cfg)
    assert ProposalService(h.proposals, h.memory, {"run"}).submit(batch(), "r")[0]["status"] == "pending_review"
    assert not h.memory.list_items()


def batch():
    return {"proposals": [{"type": "rule", "title": "enable local caching", "content": "cache",
                           "scope": {"project": "test"}, "evidence_refs": ["run"]}]}


def test_auto_active(cfg):
    h = Harness(cfg)
    service = ProposalService(h.proposals, h.memory, {"run"}, autonomy="auto")
    result, = service.submit(batch(), "r")
    item = h.memory.get(result["memory_item_id"])
    assert result["status"] == item["status"] == "active"
    assert item["content"]["source"] == "auto"
    audit, = h.approvals.all_for(result["id"])
    assert audit["actor"] == "auto" and "auto-promoted" in audit["scope"]["note"]


def test_auto_supersede(cfg):
    h = Harness(cfg)
    service = ProposalService(h.proposals, h.memory, {"run"}, autonomy="auto", governance=h.governance)
    data = batch()
    data["proposals"].append(dict(data["proposals"][0], type="constraint",
                                  title="disable local caching", content="no cache"))
    old, new = service.submit(data, "r")
    assert new["conflicts"] == [old["memory_item_id"]]
    assert h.memory.get(old["memory_item_id"])["status"] == "superseded"
    assert h.memory.get(new["memory_item_id"])["status"] == "active"

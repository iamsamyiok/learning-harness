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
    # 0.14.1 信任区: 区内覆盖直接放行, 不走审批
    assert "approval.auto_approved" not in events


def test_review_default(cfg):
    # 工具执行审批默认 review; 学习发布默认走自动合同(两者解耦, v0.6)
    assert cfg.autonomy == "review"
    assert cfg.learning_mode == "contract"
    with pytest.raises(ValueError):
        HarnessConfig(autonomy="automatic")
    with pytest.raises(ValueError):
        HarnessConfig(learning_mode="automatic")
    text, events = overwrite(cfg)
    # 0.14.1 信任区: 区内覆盖默认放行(备份), review 也不弹确认
    assert text == "new" and "approval.decided" not in events
    h = Harness(cfg)
    # 无确定性验收结论的候选被合同自动拒绝, 不进待审队列
    out = ProposalService(h.proposals, h.memory, {"run"}).submit(batch(), "r")[0]
    assert out["status"] == "rejected"
    assert out["reason_codes"] == ["CONTRACT_UNVERIFIED_RUN"]
    assert not h.memory.list_items()
    assert h.proposals.list(status="pending_review") == []


def batch():
    return {"proposals": [{"type": "rule", "title": "enable local caching", "content": "cache",
                           "scope": {"project": "test"}, "evidence_refs": ["run"]}]}


def test_auto_active(cfg):
    # autonomy="auto" 是旧别名, 等价于合同模式: 验收通过的候选自动进入试用期
    h = Harness(cfg)
    service = ProposalService(h.proposals, h.memory, {"run"}, autonomy="auto")
    result, = service.submit(batch(), "r", context={"passed": True, "outcome": "verified_success"})
    item = h.memory.get(result["memory_item_id"])
    assert result["status"] == item["status"] == "monitored"
    assert item["content"]["source"] == "contract"
    assert item["content"]["contract_state"] == "trial"
    assert item["expires_at"]  # 试用 TTL
    audit, = h.approvals.all_for(result["id"])
    assert audit["actor"] == "contract"
    assert audit["scope"]["contract"]["reason_codes"]


def test_auto_supersede(cfg):
    h = Harness(cfg)
    service = ProposalService(h.proposals, h.memory, {"run"}, autonomy="auto", governance=h.governance)
    data = batch()
    data["proposals"].append(dict(data["proposals"][0], type="constraint",
                                  title="disable local caching", content="no cache"))
    old, new = service.submit(data, "r", context={"passed": True, "outcome": "verified_success"})
    assert new["conflicts"] == [old["memory_item_id"]]
    assert h.memory.get(old["memory_item_id"])["status"] == "superseded"
    assert h.memory.get(new["memory_item_id"])["status"] == "monitored"

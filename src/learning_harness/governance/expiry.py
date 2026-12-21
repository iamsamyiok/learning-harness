# -*- coding: utf-8 -*-
"""expiry — GOV-010 有效期: 过期的批准不能继续生效; 试用/正式记忆到期自动退役;
旧版 review 模式下长期无人审理的提案会被关闭(合同模式默认不产生待审队列)。"""
from __future__ import annotations

import datetime

from ..core import errors


def _age_s(iso_ts: str) -> float | None:
    try:
        ts = datetime.datetime.fromisoformat(str(iso_ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    return (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()


class ExpiryService:
    def __init__(self, approvals, memory, proposals):
        self.approvals = approvals
        self.memory = memory
        self.proposals = proposals

    def check_approval_valid(self, target_id: str, max_age_s: int = 86400) -> tuple[bool, str]:
        """最近一次批准必须在有效期内且未被撤销/回滚。"""
        latest = self.approvals.latest_for(target_id)
        if not latest:
            return False, "无审批记录"
        if latest["decision"] != "approved":
            return False, f"最近一次审批决定为 {latest['decision']}"
        age = _age_s(latest["created_at"])
        if age is None:
            return False, "审批时间无法解析"
        if age > max_age_s:
            return False, f"审批已过期({age / 3600:.1f} 小时前, 有效期 {max_age_s / 3600:.1f} 小时)"
        return True, f"审批有效({age / 60:.0f} 分钟前)"

    def sweep_expired_proposals(self, max_age_s: int = 7 * 86400) -> list[str]:
        """超过 max_age_s 仍无人审理的 pending_review 提案 → 关闭(保留记录与原因)。"""
        closed = []
        for prop in self.proposals.list(status="pending_review"):
            age = _age_s(prop["created_at"])
            if age is not None and age > max_age_s:
                self.proposals.set_status(prop["id"], "rejected",
                                          {**prop["validation"], "reject_reason": "expired_unreviewed",
                                           "expired_after_s": max_age_s})
                closed.append(prop["id"])
        return closed

    def expire_memory(self) -> list[str]:
        """带 expires_at 且已到期的 active/monitored 记忆 → deprecated(不再注入)。"""
        expired = []
        items = self.memory.list_items(status="active") + self.memory.list_items(status="monitored")
        for item in items:
            if item.get("expires_at"):
                age = _age_s(item["expires_at"])
                if age is not None and age >= 0:
                    self.memory.set_status(item["id"], "deprecated")
                    self.memory.end_validity(item["id"])
                    self.approvals.create("memory", item["id"], "deprecated", "contract",
                                          scope={"reason": "expired",
                                                 "reason_code": "CONTRACT_TRIAL_EXPIRED"})
                    expired.append(item["id"])
        return expired

    def assert_not_expired(self, target_id: str, max_age_s: int = 86400) -> None:
        ok, reason = self.check_approval_valid(target_id, max_age_s)
        if not ok:
            raise errors.APPROVAL_EXPIRED(reason)

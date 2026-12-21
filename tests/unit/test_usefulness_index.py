# -*- coding: utf-8 -*-
"""Qwen Code 式效用索引: 常用旧主题不因变旧被挤出。"""
import datetime

from learning_harness.memory.typing import decay_factor
from learning_harness.memory.usefulness import (
    rank_private_index, retention_decision, usefulness_score)

NOW = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)


def _item(**kw):
    base = {"id": "m1", "title": "金额惯例", "item_type": "convention",
            "status": "active", "scope": {"topic": "money"},
            "content": {"memory_type": "convention"},
            "created_at": "2025-01-01T00:00:00+00:00",
            "usage_count": 0, "verified_outcomes": 0, "regression_count": 0}
    base.update(kw)
    return base


def test_old_but_useful_topic_kept_over_new_unused():
    old_useful = _item(id="old", usage_count=30, verified_outcomes=12,
                       last_used_at="2026-12-20T00:00:00+00:00")
    new_unused = _item(id="new", scope={"topic": "misc"},
                       created_at="2026-12-21T00:00:00+00:00")
    out = rank_private_index([new_unused, old_useful], capacity=1, now=NOW)
    assert [r["id"] for r in out["kept"]] == ["old"]
    assert out["evicted"][0]["reason_code"] == "USEFULNESS_EVICTED"
    assert out["topics"][0]["topic"] == "money"


def test_decay_ages_from_last_use_not_creation():
    stale = _item()
    used = _item(last_used_at="2026-12-20T00:00:00+00:00")
    assert decay_factor(used, NOW) > decay_factor(stale, NOW) * 3


def test_retention_by_usefulness_not_age():
    useful = _item(usage_count=20, verified_outcomes=8,
                   last_used_at="2026-12-01T00:00:00+00:00")
    assert retention_decision(useful, NOW)["reason_code"] == \
        "USEFULNESS_PROTECTED"
    harmful = _item(usage_count=10, verified_outcomes=0, regression_count=4)
    assert retention_decision(harmful, NOW)["action"] == "archive_candidate"
    assert usefulness_score(useful, NOW) > usefulness_score(harmful, NOW)


def test_bump_usage_records_last_used(tmp_path):
    from learning_harness.persistence.database import Database
    from learning_harness.persistence.repositories import MemoryRepo
    db = Database(str(tmp_path / "t.db"))
    repo = MemoryRepo(db)
    item_id = "mem_test_usefulness"
    repo.upsert_item(item_id, "convention", "active", "金额惯例",
                     {"topic": "money"}, 1, {"content": "负数用括号"}, [])
    repo.bump_usage(item_id)
    row = repo.get(item_id)
    assert row["usage_count"] == 1 and row["last_used_at"]

# -*- coding: utf-8 -*-
"""M6: 学习仪表盘 + SDK 稳定面。"""
from __future__ import annotations

from learning_harness.evaluation.dashboard import build_dashboard, render_html, token_trend
from learning_harness.sdk import LearningHarness


def mem(mid, title, status="active", mtype="convention", verified=0,
        regressions=0, usage=0, weak=None):
    content = {"content": title, "memory_type": mtype, "evidence_level": "E2"}
    if weak is not None:
        content["weak_injection"] = weak
    return {"id": mid, "title": title, "item_type": "rule", "status": status,
            "content": content, "verified_outcomes": verified,
            "regression_count": regressions, "usage_count": usage,
            "support_runs": [], "created_at": "2026-12-18T00:00:00+00:00",
            "scope": {}}


def test_dashboard_sections():
    memories = [
        mem("m1", "金额惯例 <script>", verified=3, usage=5),
        mem("m2", "截断教训", mtype="error_lesson", verified=2, usage=4, weak=False),
        mem("m3", "未转正教训", status="monitored", mtype="error_lesson", weak=True),
        mem("m4", "已失效", status="invalidated"),
    ]
    runs = [{"prompt_tokens": 100}, {"prompt_tokens": 200},
            {"prompt_tokens": 300}]
    dash = build_dashboard([], memories, [], runs)
    assert [m["id"] for m in dash["effective_memories"]] == ["m1", "m2"]
    avoided = dash["avoided_repeat_failures"]
    assert avoided["error_lessons_total"] == 2
    assert avoided["error_lessons_promoted"] == 1
    assert avoided["error_lessons_weak"] == 1
    assert avoided["verified_after_lesson_injection"] == 2
    assert dash["memories_by_type"]["error_lesson"]["total"] == 2
    assert dash["invalidated"][0]["id"] == "m4"
    assert token_trend(runs, bucket_size=2)[0]["avg_prompt_tokens"] == 150.0
    page = render_html(dash)
    assert "学习仪表盘" in page and "<script>" not in page
    assert "&lt;script&gt;" in page


def test_sdk_dashboard_and_stable_surface(tmp_path):
    with LearningHarness(data_dir=str(tmp_path / "d")) as lh:
        for name in ("learn_candidate", "search", "decisions", "health",
                     "skills", "curriculum", "forget", "restore", "abstract",
                     "tune", "distill", "credit_report", "dashboard",
                     "longitudinal_curve"):
            assert callable(getattr(lh, name)), name
        dash = lh.dashboard()
        assert dash["health"]["proposals_total"] == 0
        assert dash["token_trend"] == []

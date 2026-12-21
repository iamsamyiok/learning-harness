# -*- coding: utf-8 -*-
"""M6: 学习仪表盘 + SDK 稳定面。"""
from __future__ import annotations

from learning_harness.evaluation.dashboard import build_dashboard, render_html, token_trend
from learning_harness.sdk import LearningHarness


def mem(mid, title, status="active", mtype="convention", verified=0,
        regressions=0, usage=0, weak=None, created_at="2026-12-18T00:00:00+00:00"):
    content = {"content": title, "memory_type": mtype, "evidence_level": "E2"}
    if weak is not None:
        content["weak_injection"] = weak
    return {"id": mid, "title": title, "item_type": "rule", "status": status,
            "content": content, "verified_outcomes": verified,
            "regression_count": regressions, "usage_count": usage,
            "support_runs": [], "created_at": created_at,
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


def test_progress_curve_usage_helpful_rate_and_recent():
    memories = [
        mem("m1", "金额惯例", verified=3, regressions=1, usage=6,
            created_at="2026-12-18T10:00:00+00:00"),
        mem("m2", "截断避坑", status="monitored", mtype="error_lesson",
            verified=1, usage=2, weak=True,
            created_at="2026-12-20T09:00:00Z"),
        mem("m3", "已停用旧经验", status="invalidated", verified=0,
            regressions=0, usage=1, created_at="2026-12-18T12:00:00+00:00"),
        mem("m4", "无日期经验", mtype="preference", created_at=""),
    ]
    progress = build_dashboard([], memories)["progress"]
    assert progress["has_data"] is True
    assert progress["total_learned"] == 4
    assert progress["usable_count"] == 3
    assert progress["settled_count"] == 2 and progress["trial_count"] == 1
    assert progress["used_count"] == 9
    assert progress["memories_used_count"] == 3
    # 帮上忙率 = 做对 4 ÷ 有明确结果 5, 不是 ÷ 被用 9 次
    assert progress["helpful_count"] == 4
    assert progress["judged_use_count"] == 5
    assert progress["helpful_rate"] == 0.8
    assert progress["helpful_rate_percent"] == 80
    assert progress["helpful_rate_label"] == "80%"
    assert "帮上忙率 80%" in progress["summary_label"]
    assert "不等于这条经验导致了做对" in progress["note"]
    # 按日曲线补齐空缺日, 累计含停用条目
    assert [(d["date"], d["new_count"], d["cumulative_count"])
            for d in progress["learned_by_day"]] == [
        ("2026-12-18", 2, 2), ("2026-12-19", 0, 2), ("2026-12-20", 1, 3)]
    assert progress["learned_by_day"][0]["label"] == "12月18日"
    assert progress["first_learned_on"] == "2026-12-18"
    assert progress["last_learned_on"] == "2026-12-20"
    assert progress["undated_count"] == 1
    # 最近学到: 只列还能用的, 人话字段, 无日期排最后
    recent = progress["recently_learned"]
    assert [r["id"] for r in recent] == ["m2", "m1", "m4"]
    assert recent[0]["kind_label"] == "避坑经验"
    assert recent[0]["status_label"] == "刚学会，还在试用"
    assert recent[0]["learned_on"] == "2026-12-20"
    assert recent[0]["used_count"] == 2 and recent[0]["helpful_count"] == 1
    assert recent[0]["usage_label"] == "用过 2 次，其中 1 次做对了"
    assert recent[2]["learned_label"] == "学到时间不详"
    assert recent[2]["usage_label"] == "还没用上过"


def test_progress_empty_and_no_judged_uses():
    empty = build_dashboard([], [])["progress"]
    assert empty["has_data"] is False
    assert empty["total_learned"] == 0 and empty["learned_by_day"] == []
    assert empty["recently_learned"] == []
    assert empty["helpful_rate"] is None
    assert empty["helpful_rate_label"] == "还没有足够数据"
    assert "还没学到东西" in empty["empty_message"]
    # 用过但没有明确结果: 率仍为 None, 不冒充 0%
    progress = build_dashboard([], [mem("m1", "经验", usage=3)])["progress"]
    assert progress["used_count"] == 3
    assert progress["helpful_rate"] is None
    assert "还没有能判断" in progress["summary_label"]


def test_progress_learned_label_survives_windows_locale_codec(monkeypatch):
    """Windows 英文 locale(cp1252): strftime 格式串含中文会
    UnicodeEncodeError: 'charmap' codec can't encode '年'。
    日期标签不许把中文放进 strftime 格式, 只能拼字符串。"""
    import datetime

    from learning_harness.evaluation import dashboard as dash_mod

    class WinDateTime(datetime.datetime):
        def __format__(self, spec):
            # 模拟 Windows CPython: 格式串先按 locale 编码再调 C strftime
            spec.encode("cp1252")
            return super().__format__(spec)

    real_parse = dash_mod._parse_moment

    def win_parse(value):
        moment = real_parse(value)
        if moment is None:
            return None
        return WinDateTime(moment.year, moment.month, moment.day,
                           moment.hour, moment.minute, moment.second,
                           tzinfo=moment.tzinfo)

    monkeypatch.setattr(dash_mod, "_parse_moment", win_parse)
    progress = build_dashboard(
        [], [mem("m1", "金额惯例",
                 created_at="2026-12-20T09:00:00+00:00")])["progress"]
    assert progress["recently_learned"][0]["learned_label"] == \
        "2026年12月20日 学到"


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

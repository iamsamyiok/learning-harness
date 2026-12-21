# -*- coding: utf-8 -*-
"""全过程可感知回归: 活动中心/人话事件/学习判定/界面与接口。"""
from learning_harness.core.activity import ActivityCenter, learning_decision_lines
from learning_harness.harness.progress import estimate_remaining_ms, humanize_event


def test_activity_timeline_background_and_log_mirror():
    logs = []
    ac = ActivityCenter(log_fn=lambda st, lv, msg: logs.append((st, msg)))
    ac.publish("startup", "正在启动", waiting_for="启动")
    ac.publish("scheduler", "定时任务「晨报」正在做", background="scheduler")
    ac.publish("scheduler", "定时任务「晨报」做完了", done=True, background="scheduler")
    snap = ac.snapshot()
    assert snap["current"]["text"] == "正在启动"  # 后台不抢当前阶段
    assert snap["background"]["scheduler"]["state"] == "done"
    assert [e["text"] for e in snap["timeline"]][-1] == "定时任务「晨报」做完了"
    assert logs and logs[0][0] == "startup"  # 界面与日志一致
    assert ac.events_since(snap["seq"]) == []


def test_humanize_all_phases():
    for ev, frag in [
        ("startup.begin", "启动"), ("config.checked", "配置"),
        ("update.checking", "新版本"), ("scheduler.running", "定时任务"),
        ("dreaming.running", "整理"), ("proposal.created", "学到了"),
    ]:
        st = humanize_event(ev, {"name": "晨报", "title": "负数括号",
                                 "status": "monitored", "ok": True})
        assert st and frag in st["text"], ev
    rejected = humanize_event("proposal.created",
                              {"title": "空泛要求", "status": "rejected",
                               "decision": {"reason_label": "太空泛"}})
    assert "没留下来" in rejected["text"] and "太空泛" in rejected["text"]


def test_learning_decision_lines():
    lines = learning_decision_lines({"triggered": True, "proposals": [
        {"title": "负数括号", "status": "monitored"},
        {"title": "空话", "status": "rejected",
         "decision": {"reason_label": "没有具体做法"}}]})
    assert "学到了" in lines[0] and "没留下来" in lines[1]
    assert learning_decision_lines({"triggered": False,
                                    "reason_label": "没填检查标准"})[0].startswith("这次没总结")


def test_eta():
    assert estimate_remaining_ms(10000, 0, 4) is None
    assert estimate_remaining_ms(10000, 2, 4) == 10000
    assert estimate_remaining_ms(10000, 4, 4) is None


def test_activity_api_and_ui(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    from fastapi.testclient import TestClient
    from learning_harness.api.app import create_app
    from learning_harness.core.config import HarnessConfig
    cfg = HarnessConfig()
    with TestClient(create_app(cfg, data_dir=str(tmp_path))) as c:
        snap = c.get("/api/activity").json()
        assert snap["current"]["phase"] in ("startup", "config")
        texts = [e["text"] for e in snap["timeline"]]
        assert any("启动" in t for t in texts)
        assert set(snap["background"]) >= {"scheduler", "dreaming", "update"}
        html = c.get("/").text
        assert "activityBar" in html and "timeline" in html
        assert "pollActivity" in html

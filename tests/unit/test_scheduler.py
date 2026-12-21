# -*- coding: utf-8 -*-
"""scheduler 测试: 存储/增删查/到期判断/run_due 记录与不重放。纯逻辑零网络。"""
import json
from datetime import datetime, timedelta

import pytest

from learning_harness.scheduler import (Scheduler, SchedulerError, next_daily_run,
                                        parse_daily_at)
from conftest import join_threads, wait_until

T0 = datetime(2026, 12, 20, 8, 0, 0)          # 周日早上 8 点(固定时刻, 不依赖真实时钟)


@pytest.fixture
def sched(tmp_path):
    return Scheduler(tmp_path / "schedules.json")


def test_parse_and_next_daily():
    assert parse_daily_at("09:30") == (9, 30)
    for bad in ("9:30", "24:00", "12:60", "早上九点", ""):
        with pytest.raises(SchedulerError):
            parse_daily_at(bad)
    assert next_daily_run("09:30", T0) == datetime(2026, 12, 20, 9, 30)
    assert next_daily_run("07:00", T0) == datetime(2026, 12, 21, 7, 0)   # 今天过了→明天
    assert next_daily_run("08:00", T0) == datetime(2026, 12, 21, 8, 0)   # 正好相等→明天


def test_add_daily_and_interval(sched, tmp_path):
    daily = sched.add_task("晨报", "汇总新闻", daily_at="09:30", now=T0)
    assert daily["kind"] == "daily" and daily["next_run_at"] == "2026-12-20T09:30:00"
    assert daily["enabled"] is True and daily["last_status"] is None
    interval = sched.add_task("巡检", interval_minutes=45, now=T0)
    assert interval["kind"] == "interval"
    assert interval["next_run_at"] == "2026-12-20T08:45:00"
    # 落盘了, 新实例读得到(存数据目录文件的语义)
    again = Scheduler(tmp_path / "schedules.json")
    assert [t["name"] for t in again.list_tasks()] == ["晨报", "巡检"]
    raw = json.loads((tmp_path / "schedules.json").read_text(encoding="utf-8"))
    assert raw["version"] == 1 and len(raw["tasks"]) == 2


def test_add_validation(sched):
    with pytest.raises(SchedulerError):
        sched.add_task("", daily_at="09:00", now=T0)
    with pytest.raises(SchedulerError):       # 两种排期都没给
        sched.add_task("x", now=T0)
    with pytest.raises(SchedulerError):       # 两种都给
        sched.add_task("x", daily_at="09:00", interval_minutes=10, now=T0)
    with pytest.raises(SchedulerError):
        sched.add_task("x", daily_at="25:00", now=T0)
    for bad in (0, -5, 1.5, True, 10 ** 9):
        with pytest.raises(SchedulerError):
            sched.add_task("x", interval_minutes=bad, now=T0)
    assert sched.list_tasks() == []           # 校验失败不落盘


def test_remove_and_get(sched):
    task = sched.add_task("临时", interval_minutes=10, now=T0)
    assert sched.get_task(task["id"])["name"] == "临时"
    assert sched.remove_task(task["id"]) is True
    assert sched.remove_task(task["id"]) is False
    assert sched.get_task(task["id"]) is None
    assert sched.list_tasks() == []


def test_due_judgement(sched):
    sched.add_task("晨报", daily_at="09:30", now=T0)
    sched.add_task("巡检", interval_minutes=45, now=T0)
    assert sched.due_tasks(T0) == []
    due = sched.due_tasks(datetime(2026, 12, 20, 8, 45))
    assert [t["name"] for t in due] == ["巡检"]          # 到点即到期(含相等)
    due = sched.due_tasks(datetime(2026, 12, 20, 10, 0))
    assert [t["name"] for t in due] == ["巡检", "晨报"]   # 按 next_run_at 排序


def test_run_due_records_and_advances(sched):
    task = sched.add_task("巡检", "检查状态", interval_minutes=45, now=T0)
    ran = []
    results = sched.run_due(lambda t: ran.append(t["name"]) or "一切正常",
                            now=datetime(2026, 12, 20, 8, 50))
    assert ran == ["巡检"]
    assert results[0]["status"] == "ok" and results[0]["result"] == "一切正常"
    saved = sched.get_task(task["id"])
    assert saved["last_status"] == "ok" and saved["last_result"] == "一切正常"
    assert saved["last_run_at"] == "2026-12-20T08:50:00"
    # 从本次运行时刻重新计时, 不是原计划+45(不补跑积压)
    assert saved["next_run_at"] == "2026-12-20T09:35:00"
    # 没到期再跑 = 空, 不重复执行
    assert sched.run_due(lambda t: "x", now=datetime(2026, 12, 20, 9, 0)) == []


def test_run_due_daily_skips_missed_days(sched):
    task = sched.add_task("晨报", daily_at="09:30", now=T0)
    # 停机三天后才跑: 只跑一次, 下次是明天 09:30, 不连补三天
    results = sched.run_due(lambda t: "done", now=datetime(2026, 12, 23, 10, 0))
    assert len(results) == 1
    assert sched.get_task(task["id"])["next_run_at"] == "2026-12-24T09:30:00"


def test_run_due_error_recorded_and_batch_continues(sched):
    bad = sched.add_task("会失败的", interval_minutes=10, now=T0)
    good = sched.add_task("正常的", interval_minutes=10, now=T0)

    def callback(task):
        if task["name"] == "会失败的":
            raise RuntimeError("boom")
        return "ok-result"

    results = sched.run_due(callback, now=T0 + timedelta(minutes=10))
    assert [r["status"] for r in results] == ["error", "ok"]
    saved_bad = sched.get_task(bad["id"])
    assert saved_bad["last_status"] == "error" and "boom" in saved_bad["last_result"]
    assert saved_bad["next_run_at"] == "2026-12-20T08:20:00"   # 失败也推进, 不热循环重试
    assert sched.get_task(good["id"])["last_status"] == "ok"


def test_run_due_advances_before_callback(sched):
    """不重放: callback 执行时, 盘上 next_run_at 已推进(崩溃也不会重跑)。"""
    task = sched.add_task("巡检", interval_minutes=30, now=T0)
    seen = {}

    def callback(t):
        seen["on_disk_next"] = sched.get_task(task["id"])["next_run_at"]
        return None

    sched.run_due(callback, now=T0 + timedelta(minutes=30))
    assert seen["on_disk_next"] == "2026-12-20T09:00:00"
    assert sched.get_task(task["id"])["last_result"] == ""     # None 结果记空串


def test_disabled_never_due_and_reenable_reschedules(sched):
    task = sched.add_task("晨报", daily_at="09:30", now=T0)
    assert sched.set_enabled(task["id"], False) is True
    assert sched.due_tasks(datetime(2026, 12, 25, 10, 0)) == []
    assert sched.list_tasks(enabled_only=True) == []
    # 重新启用: 从现在排期, 不补跑停用期间的
    assert sched.set_enabled(task["id"], True, now=datetime(2026, 12, 25, 10, 0)) is True
    assert sched.get_task(task["id"])["next_run_at"] == "2026-12-26T09:30:00"
    assert sched.set_enabled("不存在的id", True) is False


def test_corrupt_file_fails_closed(sched, tmp_path):
    path = tmp_path / "schedules.json"
    path.write_text("{不是JSON", encoding="utf-8")
    with pytest.raises(SchedulerError, match="原文件没动"):
        sched.list_tasks()
    with pytest.raises(SchedulerError):
        sched.add_task("x", interval_minutes=10, now=T0)
    assert path.read_text(encoding="utf-8") == "{不是JSON"    # 没被覆盖


def test_default_path_in_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path))
    from learning_harness.scheduler import default_schedule_path
    assert default_schedule_path() == tmp_path / "data" / "schedules.json"
    s = Scheduler()                                            # 默认路径可直接用
    s.add_task("默认位置", interval_minutes=5, now=T0)
    assert (tmp_path / "data" / "schedules.json").exists()


def test_concurrent_instances_save_without_tmp_collision(tmp_path):
    """Windows 回归: API 每请求新建 Scheduler + 后台线程并发保存,
    共用 tmp 名会抢锁/覆盖。唯一 tmp 名后并发保存不报错、文件可读。"""
    import threading
    path = tmp_path / "schedules.json"
    errors = []
    barrier = threading.Barrier(8)   # 同时起跑, 确定性制造并发而非靠调度碰运气

    def worker(n):
        try:
            barrier.wait(timeout=30)
            Scheduler(path).add_task(f"任务{n}", interval_minutes=10, now=T0)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    join_threads(threads, description="并发保存线程")
    assert errors == []
    assert Scheduler(path).list_tasks()  # 文件没写坏
    # tmp 清理干净(Windows 杀毒可能延迟释放句柄, 等它消失而非立即断言)
    wait_until(lambda: not list(tmp_path.glob("*.lh-tmp")),
               timeout_s=15, description="tmp 文件清理干净")


def test_save_retries_when_target_locked(tmp_path, monkeypatch):
    """Windows 回归: 目标文件被占用时 os.replace 抛 PermissionError,
    应短暂重试而不是直接失败(杀毒/索引短暂占用)。"""
    # 原子写已统一走 core.fsutil; 只换 fsutil 模块的 os 引用,
    # 不动全局 os.replace(防污染同进程其他线程)
    import types

    import learning_harness.core.fsutil as fsutil
    real_replace = fsutil.os.replace
    calls = {"n": 0}

    def flaky_replace(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("file in use")
        return real_replace(src, dst)

    fake_os = types.SimpleNamespace(replace=flaky_replace, path=fsutil.os.path,
                                    getpid=fsutil.os.getpid)
    monkeypatch.setattr(fsutil, "os", fake_os)
    s = Scheduler(tmp_path / "schedules.json")
    s.add_task("晨报", daily_at="09:30", now=T0)
    assert calls["n"] == 3
    assert s.list_tasks()[0]["name"] == "晨报"


def test_concurrent_instances_do_not_lose_tasks(tmp_path):
    """跨实例并发 add_task 不丢任务(进程级路径锁串行化 load-modify-save)。"""
    import threading
    path = tmp_path / "schedules.json"
    barrier = threading.Barrier(8)
    errors = []

    def worker(n):
        try:
            barrier.wait(timeout=30)
            Scheduler(path).add_task(f"任务{n}", interval_minutes=10, now=T0)
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    join_threads(threads, description="跨实例并发线程")
    assert errors == []
    assert len(Scheduler(path).list_tasks()) == 8

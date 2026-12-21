# -*- coding: utf-8 -*-
"""scheduler — 定时任务(纯逻辑, 无后台线程): 存储 + 到期判断 + run_due 执行。

定位: 只管"什么时候该跑、跑完记什么", 不管任务本身怎么执行——执行由调用方
(CLI/API/serve 循环)传 callback 进来。本模块不启动线程、不睡觉、不联网,
因此可完全离线单测; 谁来周期性调用 run_due 由上层决定。

两种排期(本地时间, 二选一):
- daily_at="HH:MM": 每天这个时刻跑一次
- interval_minutes=N: 每 N 分钟跑一次(首次在创建后 N 分钟)

存储: JSON 文件, 默认在数据目录(default_data_dir()/schedules.json),
原子写(临时文件 + os.replace); 文件损坏时抛 SchedulerError 且不覆盖原文件
(fail closed, 免得把用户的任务静默清掉)。

不重放纪律(与 AGENTS.md 一致): run_due 在调用 callback **之前**先推进
next_run_at 并落盘, 跑完再记录结果。进程中途崩溃最多丢一条结果记录,
不会把可能已发生副作用的任务重跑一遍。错过的时间不补跑: daily 跳到
下一个未来时刻, interval 从本次运行时刻重新计时, 避免积压爆发。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

__all__ = ["Scheduler", "SchedulerError", "parse_daily_at", "next_daily_run",
           "default_schedule_path"]

_DAILY_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
MAX_INTERVAL_MINUTES = 60 * 24 * 366          # 上限一年, 防手滑填天文数字
RESULT_MAX_CHARS = 2000


class SchedulerError(Exception):
    """定时任务存储/参数错误(message 可直接给用户看, 人话)。"""


def default_schedule_path() -> Path:
    """默认存数据目录下 schedules.json(与 config 的数据目录同一套规则)。"""
    from .core.config import default_data_dir
    return default_data_dir() / "schedules.json"


def parse_daily_at(value: str) -> tuple[int, int]:
    """校验 "HH:MM"(24 小时制), 返回 (时, 分); 不合法抛 SchedulerError。"""
    m = _DAILY_RE.match(str(value or "").strip())
    if not m:
        raise SchedulerError(f"每天的时间要写成 HH:MM(比如 09:30), 收到: {value!r}")
    return int(m.group(1)), int(m.group(2))


def _naive_local(now: datetime) -> datetime:
    """统一成本地 naive 时间: 带时区的先换算到本地再去掉时区标记。"""
    if now.tzinfo is not None:
        return now.astimezone().replace(tzinfo=None)
    return now


def next_daily_run(daily_at: str, after: datetime) -> datetime:
    """after 之后下一个 daily_at 时刻(严格大于 after, 今天过了就明天)。"""
    hour, minute = parse_daily_at(daily_at)
    after = _naive_local(after)
    candidate = after.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= after:
        candidate += timedelta(days=1)
    return candidate


def _next_run(task: dict, after: datetime) -> datetime:
    if task["kind"] == "daily":
        return next_daily_run(task["daily_at"], after)
    return _naive_local(after) + timedelta(minutes=int(task["interval_minutes"]))


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat(timespec="seconds") if dt else None


def _parse_iso(value) -> datetime | None:
    if not value:
        return None
    try:
        return _naive_local(datetime.fromisoformat(str(value)))
    except ValueError:
        return None


class Scheduler:
    """定时任务存储与到期执行。path=None 时用数据目录默认位置。

    clock 可注入(测试用); 每个方法也接受 now= 覆盖, 二者都没有就用本地时间。
    任务 dict 字段: id/name/prompt/kind(daily|interval)/daily_at/interval_minutes/
    enabled/created_at/last_run_at/last_status(ok|error|None)/last_result/next_run_at。
    """

    # 同进程多实例(API 每请求新建 + 后台线程)必须共用同一把锁,
    # 否则 load-modify-save 竞态丢任务, Windows 上 os.replace 还会
    # 互相抢锁抛 PermissionError。按解析后路径登记进程级锁。
    _path_locks: dict[str, threading.RLock] = {}
    _path_locks_guard = threading.Lock()

    def __init__(self, path: str | Path | None = None,
                 clock: Callable[[], datetime] | None = None):
        self.path = Path(path) if path is not None else default_schedule_path()
        self._clock = clock or datetime.now
        key = os.path.normcase(os.path.abspath(str(self.path)))
        with Scheduler._path_locks_guard:
            self._lock = Scheduler._path_locks.setdefault(
                key, threading.RLock())

    # ── 内部: 读写 ──────────────────────────────────────────────
    def _now(self, now: datetime | None) -> datetime:
        return _naive_local(now if now is not None else self._clock())

    def _load(self) -> list[dict]:
        if not self.path.exists():
            return []
        raw = None
        for attempt in range(10):  # Windows: replace 瞬间读文件可能被锁
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                break
            except PermissionError:
                if attempt == 9:
                    raise SchedulerError(
                        f"定时任务文件被占用, 读不了({self.path})。"
                        "关掉占用它的程序再重试。")
                time.sleep(0.05 * (attempt + 1))
            except (OSError, ValueError) as e:
                raise SchedulerError(
                    f"定时任务文件读不了({self.path}): {e}。原文件没动, 修好或移走它再重试。")
        tasks = raw.get("tasks") if isinstance(raw, dict) else raw
        if not isinstance(tasks, list) or not all(isinstance(t, dict) for t in tasks):
            raise SchedulerError(
                f"定时任务文件格式不对({self.path})。原文件没动, 修好或移走它再重试。")
        return tasks

    def _save(self, tasks: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Windows: 多个 Scheduler 实例(API 每请求新建 + 后台线程)共用同一
        # tmp 名会互相覆盖/抢锁, os.replace 目标被占用时抛 PermissionError
        # (杀毒/索引短暂占用也一样)。tmp 名带 pid+uuid 唯一化, replace
        # 遇 PermissionError 短暂重试, 失败清理 tmp 不留垃圾。
        tmp = self.path.with_name(
            f"{self.path.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp.write_text(json.dumps({"version": 1, "tasks": tasks},
                                      ensure_ascii=False, indent=1),
                           encoding="utf-8", newline="\n")
            last: OSError | None = None
            for attempt in range(10):
                try:
                    os.replace(tmp, self.path)  # 原子替换, 崩溃不留半截文件
                    return
                except PermissionError as e:    # Windows 文件锁, 等一等再试
                    last = e
                    time.sleep(0.05 * (attempt + 1))
            raise SchedulerError(
                f"定时任务文件被占用, 写不进去({self.path}): {last}。"
                "关掉占用它的程序再重试。")
        finally:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass

    # ── 增删查 ──────────────────────────────────────────────────
    def add_task(self, name: str, prompt: str = "", *, daily_at: str | None = None,
                 interval_minutes: int | None = None, enabled: bool = True,
                 now: datetime | None = None) -> dict:
        """新建任务, 返回任务 dict 副本。daily_at 与 interval_minutes 必须二选一。"""
        name = str(name or "").strip()
        if not name:
            raise SchedulerError("定时任务要有个名字, 方便你认出来。")
        if (daily_at is None) == (interval_minutes is None):
            raise SchedulerError("排期二选一: 每天固定时间(daily_at='09:30')"
                                 "或每隔多少分钟(interval_minutes=60)。")
        if daily_at is not None:
            parse_daily_at(daily_at)          # 先校验再落盘
            kind, daily, interval = "daily", str(daily_at).strip(), None
        else:
            if (not isinstance(interval_minutes, int) or isinstance(interval_minutes, bool)
                    or not 1 <= interval_minutes <= MAX_INTERVAL_MINUTES):
                raise SchedulerError(
                    f"间隔分钟数要是 1 到 {MAX_INTERVAL_MINUTES} 之间的整数, "
                    f"收到: {interval_minutes!r}")
            kind, daily, interval = "interval", None, interval_minutes
        moment = self._now(now)
        with self._lock:
            tasks = self._load()
            task = {
                "id": uuid.uuid4().hex[:12],
                "name": name,
                "prompt": str(prompt or ""),
                "kind": kind,
                "daily_at": daily,
                "interval_minutes": interval,
                "enabled": bool(enabled),
                "created_at": _iso(moment),
                "last_run_at": None,
                "last_status": None,
                "last_result": None,
                "next_run_at": None,
            }
            task["next_run_at"] = _iso(_next_run(task, moment))
            tasks.append(task)
            self._save(tasks)
            return dict(task)

    def list_tasks(self, *, enabled_only: bool = False) -> list[dict]:
        with self._lock:
            tasks = self._load()
        return [dict(t) for t in tasks if t.get("enabled") or not enabled_only]

    def get_task(self, task_id: str) -> dict | None:
        for task in self.list_tasks():
            if task.get("id") == task_id:
                return task
        return None

    def remove_task(self, task_id: str) -> bool:
        with self._lock:
            tasks = self._load()
            kept = [t for t in tasks if t.get("id") != task_id]
            if len(kept) == len(tasks):
                return False
            self._save(kept)
            return True

    def set_enabled(self, task_id: str, enabled: bool,
                    now: datetime | None = None) -> bool:
        """启停任务。重新启用时从现在重新排期, 不补跑停用期间错过的。"""
        with self._lock:
            tasks = self._load()
            for task in tasks:
                if task.get("id") == task_id:
                    task["enabled"] = bool(enabled)
                    if enabled:
                        task["next_run_at"] = _iso(_next_run(task, self._now(now)))
                    self._save(tasks)
                    return True
            return False

    # ── 到期与执行 ──────────────────────────────────────────────
    @staticmethod
    def is_due(task: dict, now: datetime) -> bool:
        if not task.get("enabled"):
            return False
        nxt = _parse_iso(task.get("next_run_at"))
        return nxt is not None and nxt <= _naive_local(now)

    def due_tasks(self, now: datetime | None = None) -> list[dict]:
        moment = self._now(now)
        due = [t for t in self.list_tasks() if self.is_due(t, moment)]
        return sorted(due, key=lambda t: t.get("next_run_at") or "")

    def run_due(self, callback: Callable[[dict], object],
                now: datetime | None = None) -> list[dict]:
        """执行所有到期任务: callback(任务dict副本) -> 结果(转字符串记录)。

        每个任务先推进 next_run_at 并落盘再调 callback(防崩溃重放);
        callback 抛异常记 last_status='error' 且不中断其他任务。
        返回 [{id, name, status, result, ran_at, next_run_at}, ...]。
        """
        moment = self._now(now)
        results: list[dict] = []
        for due in self.due_tasks(moment):
            with self._lock:
                tasks = self._load()
                task = next((t for t in tasks if t.get("id") == due["id"]), None)
                if task is None or not self.is_due(task, moment):
                    continue                  # 已被删/停用/改期, 跳过不跑
                task["last_run_at"] = _iso(moment)
                task["next_run_at"] = _iso(_next_run(task, moment))
                self._save(tasks)             # 先落盘再执行: 副作用不重放
                snapshot = dict(task)
            try:
                outcome = callback(snapshot)
                status = "ok"
                text = "" if outcome is None else str(outcome)
            except Exception as e:            # 单个任务失败不拖垮整批
                status, text = "error", f"{type(e).__name__}: {e}"
            text = text[:RESULT_MAX_CHARS]
            with self._lock:
                tasks = self._load()
                for task in tasks:
                    if task.get("id") == snapshot["id"]:
                        task["last_status"] = status
                        task["last_result"] = text
                        break
                self._save(tasks)
            results.append({"id": snapshot["id"], "name": snapshot["name"],
                            "status": status, "result": text,
                            "ran_at": _iso(moment),
                            "next_run_at": snapshot["next_run_at"]})
        return results

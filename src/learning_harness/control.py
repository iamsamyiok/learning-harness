# -*- coding: utf-8 -*-
"""control — ctl 任务控制契约(借 freehand-rs ctl 思想, 按 lh 形态适配)。

补的短板: lh 只有前台 run 与网页停止按钮; 其他 Agent/脚本无法可靠地
提交任务、查状态、快速取消、判断终态(「不能卡在那里」体感 + A2A 驱动)。

契约:
- 队列崩溃安全: 任务表 JSON 原子写(ctl-queue.json), 状态变更先落盘;
- 每任务独立 worker 子进程(新进程组), 取消 = 写取消标志 + 杀整棵
  进程树(POSIX killpg / Windows taskkill /T), 不等模型回话;
- 孤儿对账: worker 进程已死而任务仍 running → 标记 failed(interrupted),
  绝不静默重跑(副作用可能已发生, 与 AGENTS.md 不重放纪律一致);
- 墙钟预算: 每任务 timeout_s, worker 内强制, 超时终态 failed(timeout);
- stdout 单 JSON: ctl 各命令只往 stdout 打一个 JSON 对象;
- 稳定退出码: 0=成功/完成, 1=任务失败, 2=用法/不存在, 3=已取消或中断,
  4=等待超时(wait 未等到终态)。run/resume 沿用 0/1, ctl 用全表。
- 事件流: 每任务 events.jsonl(lh.event/1 脱敏标准化), result.json 终态。
队列文件损坏 fail closed: 报错不覆盖, 免得静默清掉用户任务。
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .core.fsutil import atomic_write_text

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 3
EXIT_WAIT_TIMEOUT = 4

TERMINAL = ("done", "failed", "cancelled", "interrupted", "waiting_user")


class ControlError(Exception):
    """ctl 契约错误(message 人话, exit_code 稳定)。"""

    def __init__(self, message: str, exit_code: int = EXIT_USAGE):
        super().__init__(message)
        self.exit_code = exit_code


def exit_code_for(status: str) -> int:
    return {"done": EXIT_OK, "waiting_user": EXIT_OK,
            "failed": EXIT_FAILED,
            "cancelled": EXIT_CANCELLED,
            "interrupted": EXIT_CANCELLED}.get(status, EXIT_OK)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pid_alive(pid: int) -> bool:
    from .application.run_service import pid_alive as _alive
    return _alive(int(pid or 0))


def kill_tree(pid: int) -> bool:
    """杀整棵进程树。POSIX: worker 以新会话启动, killpg 整组;
    Windows: taskkill /T /F。只杀 ctl 自己拉起的 worker pid。"""
    pid = int(pid or 0)
    if pid <= 0 or pid == os.getpid():
        return False
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                os.kill(pid, signal.SIGTERM)
            for _ in range(20):                 # 最多等 1 秒优雅退出
                if not pid_alive(pid):
                    break
                time.sleep(0.05)
            if pid_alive(pid):
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
        return True
    except Exception:
        return False


class ControlQueue:
    """ctl 队列: data_dir/ctl-queue.json + ctl/<task_id>/{events,result,cancel}。"""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.queue_path = self.data_dir / "ctl-queue.json"
        self.ctl_dir = self.data_dir / "ctl"
        self.ctl_dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _queue_lock(self):
        """跨进程队列锁: 并行 worker 同时写终态时防 load-save 丢更新。

        POSIX flock / Windows msvcrt 字节锁; 锁文件只作互斥, 不存数据。
        拿不到锁时阻塞等待(临界区只有一次 JSON 读写, 很短)。"""
        lock_path = self.data_dir / "ctl-queue.lock"
        fh = open(lock_path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                while True:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                        break
                    except OSError:
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    # ── 存储 ──
    def _load(self) -> list[dict]:
        if not self.queue_path.exists():
            return []
        try:
            raw = json.loads(self.queue_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ControlError(
                f"ctl 队列文件读不了({self.queue_path}): {e}。"
                "原文件没动, 修好或移走它再重试。")
        tasks = raw.get("tasks") if isinstance(raw, dict) else raw
        if not isinstance(tasks, list) or not all(
                isinstance(t, dict) for t in tasks):
            raise ControlError(
                f"ctl 队列文件格式不对({self.queue_path})。原文件没动。")
        return tasks

    def _save(self, tasks: list[dict]) -> None:
        atomic_write_text(self.queue_path, json.dumps(
            {"version": 1, "tasks": tasks}, ensure_ascii=False, indent=1))

    def task_dir(self, task_id: str) -> Path:
        d = self.ctl_dir / task_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ── 对账: 孤儿绝不静默重跑 ──
    def reconcile(self) -> list[dict]:
        with self._queue_lock():
            return self._reconcile_locked()

    def _reconcile_locked(self) -> list[dict]:
        tasks = self._load()
        changed = []
        for t in tasks:
            if t.get("status") in ("queued", "running"):
                pid = int(t.get("pid") or 0)
                started = t.get("started_at")
                if pid and not pid_alive(pid):
                    # worker 已死但没写终态: 可能已产生副作用, 只标记不重跑
                    t["status"] = "interrupted"
                    t["error_code"] = "INTERRUPTED"
                    t["finished_at"] = _now()
                    t["note"] = "worker 进程已消失, 任务标记中断, 未自动重跑"
                    changed.append(t)
                elif not pid and started:
                    t["status"] = "interrupted"
                    t["error_code"] = "INTERRUPTED"
                    t["finished_at"] = _now()
                    changed.append(t)
        if changed:
            self._save(tasks)
            for t in changed:      # 台账: 中断也记, 成功率不藏失败
                self._ledger(t, None)
        return changed

    def _ledger(self, task: dict, result: dict | None) -> None:
        try:
            from .harness.task_ledger import record_terminal
            record_terminal(self.data_dir, task, result,
                            events=self.events(task["id"], limit=500))
        except Exception:
            pass                    # 台账失败绝不挡任务终态

    def get(self, task_id: str, *, reconcile: bool = True) -> dict:
        if reconcile:
            self.reconcile()
        for t in self._load():
            if t.get("id") == task_id:
                return dict(t)
        raise ControlError(f"ctl 任务不存在: {task_id}")

    def list(self, limit: int = 20) -> list[dict]:
        self.reconcile()
        return [dict(t) for t in self._load()[-max(1, int(limit)):][::-1]]

    # ── 提交 / 取消 / 终态 ──
    def submit(self, goal: str, *, acceptance: dict | None = None,
               workspace: str = "", timeout_s: int = 900,
               learn: bool | None = None, spawn: bool = True,
               config_path: str = "") -> dict:
        goal = str(goal or "").strip()
        if not goal:
            raise ControlError("ctl submit 需要任务内容")
        task_id = "ctl_" + uuid.uuid4().hex[:16]
        # 敏感活提示: 派活前扫描, 警告随任务记录返回调用方(不硬拦,
        # 不回显原文); 免费渠道可能记录 prompt, 先提示再发送。
        from .harness.sensitive import scan_sensitive
        sensitive = scan_sensitive(goal)
        task = {"id": task_id, "goal": goal[:2000],
                "sensitive_warning": sensitive["warning"],
                "sensitive_categories": sensitive["categories"],
                "acceptance": acceptance or {}, "workspace": workspace,
                "timeout_s": max(10, int(timeout_s or 900)),
                "learn": learn, "config_path": config_path,
                "status": "queued", "pid": 0, "run_id": "",
                "created_at": _now(), "started_at": "", "finished_at": "",
                "error_code": "", "note": ""}
        with self._queue_lock():
            tasks = self._load()
            tasks.append(task)
            self._save(tasks)                   # 先落盘再拉 worker(崩溃可对账)
        self.task_dir(task_id)
        if spawn:
            pid = self._spawn_worker(task_id)
            self._update_if(task_id, ("queued",), pid=pid,
                            status="running", started_at=_now())
            task = self.get(task_id, reconcile=False)
        return task

    def _spawn_worker(self, task_id: str) -> int:
        log_path = self.task_dir(task_id) / "worker.log"
        log = open(log_path, "ab")
        cmd = [sys.executable, "-m", "learning_harness.main",
               "ctl", "_worker", task_id,
               "--data-dir", str(self.data_dir)]
        kwargs: dict = {"stdout": log, "stderr": log,
                        "stdin": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            kwargs["start_new_session"] = True   # 独立进程组, 取消杀整棵树
        proc = subprocess.Popen(cmd, **kwargs)
        log.close()
        return proc.pid

    def _update(self, task_id: str, **fields) -> dict:
        with self._queue_lock():
            tasks = self._load()
            for t in tasks:
                if t.get("id") == task_id:
                    t.update(fields)
                    self._save(tasks)
                    return dict(t)
        raise ControlError(f"ctl 任务不存在: {task_id}")

    def _update_if(self, task_id: str, allowed_statuses, **fields):
        """仅当当前状态在 allowed 内才更新; 否则返回 None 不动。

        防并行竞态: dispatcher 拉起 worker 后任务已被取消/终结,
        不能再被写回 running; finish 不能覆盖 cancelled。"""
        with self._queue_lock():
            tasks = self._load()
            for t in tasks:
                if t.get("id") == task_id:
                    if t.get("status") not in allowed_statuses:
                        return None
                    t.update(fields)
                    self._save(tasks)
                    return dict(t)
        raise ControlError(f"ctl 任务不存在: {task_id}")

    def cancel(self, task_id: str) -> dict:
        task = self.get(task_id)
        if task["status"] in TERMINAL:
            return {**task, "cancel_requested": False,
                    "note": task.get("note") or "任务已是终态, 无需取消"}
        # 先写取消标志(worker 协作退出), 再杀进程树(不等模型回话)
        try:
            atomic_write_text(self.task_dir(task_id) / "cancel", _now())
        except OSError:
            pass
        killed = kill_tree(int(task.get("pid") or 0))
        updated = self._update_if(
            task_id, ("queued", "running"), status="cancelled",
            error_code="CANCELLED", finished_at=_now(),
            note="已取消" + ("(进程树已终止)" if killed else ""))
        if updated is None:                 # 取消途中已终态, 不覆盖
            return {**self.get(task_id, reconcile=False),
                    "cancel_requested": False}
        self._ledger(updated, None)
        return {**updated, "cancel_requested": True}

    def cancel_requested(self, task_id: str) -> bool:
        return (self.ctl_dir / task_id / "cancel").exists()

    def finish(self, task_id: str, status: str, result: dict) -> dict:
        """worker 写终态: result.json 原子写 + 队列状态。已取消的不覆盖。"""
        task = self.get(task_id, reconcile=False)
        if task["status"] == "cancelled":
            return task
        atomic_write_text(self.task_dir(task_id) / "result.json",
                          json.dumps(result, ensure_ascii=False, indent=1,
                                     default=str))
        updated = self._update_if(
            task_id, ("queued", "running"), status=status,
            finished_at=_now(),
            run_id=str(result.get("run_id") or task.get("run_id") or ""),
            error_code=str(result.get("error_code") or ""))
        if updated is None:                 # 已取消/终态, 不覆盖
            return self.get(task_id, reconcile=False)
        if not result.get("channel"):   # 渠道从事件流 failover 末站补
            for ev in reversed(self.events(task_id, limit=200)):
                to = (ev.get("data") or {}).get("to")
                if ev.get("type") == "model.failover" and to:
                    result = {**result, "channel": to,
                              "provider_errors": {
                                  **(result.get("provider_errors") or {}),
                                  "failovers": max(1, int(
                                      (result.get("provider_errors")
                                       or {}).get("failovers") or 0))}}
                    break
        self._ledger(updated, result)
        return updated

    def result(self, task_id: str) -> dict | None:
        p = self.ctl_dir / task_id / "result.json"
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def events(self, task_id: str, limit: int = 200) -> list[dict]:
        from .core.events import read_events
        return read_events(self.ctl_dir / task_id / "events.jsonl",
                           limit=limit)

    def follow(self, task_id: str, *, after_seq: int = 0,
               timeout_s: float = 30.0) -> dict:
        """阻塞等新事件(推送语义, Quick 项5): 监控方不再轮询 status。"""
        from .harness.event_push import follow_events
        return follow_events(self.ctl_dir / task_id / "events.jsonl",
                             after_seq=after_seq, timeout_s=timeout_s)

    def public(self, task: dict, *, with_result: bool = False,
               with_events: int = 0) -> dict:
        out = {k: task.get(k) for k in
               ("id", "status", "goal", "run_id", "pid", "timeout_s",
                "created_at", "started_at", "finished_at", "error_code",
                "note", "sensitive_warning")}
        out["exit_code"] = exit_code_for(str(task.get("status") or ""))
        # 一句话人话进展: 监控方不用读事件流就知道卡在哪一步
        last = self.events(task["id"], limit=1)
        out["progress"] = (last[0].get("summary") if last else "") or ""
        out["waiting_for"] = (last[0].get("waiting_for") if last else "") or ""
        if with_result:
            out["result"] = self.result(task["id"])
        if with_events:
            out["events"] = self.events(task["id"], limit=with_events)
        return out

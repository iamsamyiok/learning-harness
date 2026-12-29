# -*- coding: utf-8 -*-
"""bgshell — 后台 shell 三件套(2026-12-13, B3): run_bg 提交 / poll 查状态 / read 取输出。

长构建/测试套件不再占阻塞轮次。状态与输出落在工作区 .lh-jobs/<id>/ 下(崩溃可续查);
提交时走与 shell.run 相同的审批闸和环境脱敏。
"""
from __future__ import annotations

import os
import subprocess
import time
import uuid

from .shell import _child_env, _translate_python

NL = chr(10)
from .workspace import ToolError, tool

JOBS_DIR = ".lh-jobs"
MAX_TAIL = 3000


def _jobs_root(workspace_root: str):
    d = os.path.join(workspace_root, JOBS_DIR)
    os.makedirs(d, exist_ok=True)
    return d


@tool("shell.run_bg",
      "后台执行一条 shell 命令(不阻塞), 立即返回 job id; 用 shell.poll 查状态、shell.read 取输出。"
      "审批/环境脱敏/危险模式拦截与 shell.run 相同。",
      args={"command": ("str", True), "subdir": ("str", False)},
      risk="high", side_effects=True, approval="always", idempotent=False)
def run_bg(workspace_root: str, args: dict) -> str:
    command = str(args["command"])
    cwd = workspace_root
    if args.get("subdir"):
        cwd = str(resolve_in_workspace(workspace_root, args["subdir"], must_exist=True))
    # uuid 段加长且目录不许已存在: 同秒批量提交不能撞同一 job 目录
    # (Windows 时钟粗, 靠时间戳唯一化不可靠)
    for _ in range(10):
        jid = time.strftime("%H%M%S") + "-" + uuid.uuid4().hex[:12]
        jd = os.path.join(_jobs_root(workspace_root), jid)
        try:
            os.makedirs(jd)
            break
        except FileExistsError:
            continue
    out_f = open(os.path.join(jd, "out.log"), "wb")
    err_f = open(os.path.join(jd, "err.log"), "wb")
    popen_kw = {}
    if os.name == "posix":
        popen_kw["start_new_session"] = True  # 独立进程组, 可整组终止不残留
    elif os.name == "nt":
        popen_kw["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                     | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # stdin DEVNULL: 后台命令读 stdin 会永久挂起(同 shell.run 探针)
    proc = subprocess.Popen(_translate_python(command), shell=True, cwd=cwd, env=_child_env(),
                            stdin=subprocess.DEVNULL,
                            stdout=out_f, stderr=err_f, **popen_kw)
    (out_f).close()
    (err_f).close()
    import json as _json
    with open(os.path.join(jd, "job.json"), "w", encoding="utf-8") as f:
        _json.dump({"id": jid, "command": command[:500], "pid": proc.pid,
                    "started": time.time()}, f, ensure_ascii=False)
    return f"[shell.run_bg] job={jid} pid={proc.pid} 已提交(输出在 .lh-jobs/{jid}/)"


def _pid_alive(pid) -> bool:
    """进程是否还活着。Windows 上 os.kill(pid, 0) 不是探活(0=CTRL_C_EVENT,
    会误发控制台事件或直接报错), 必须用 OpenProcess+GetExitCodeProcess。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            if not handle:
                return False
            try:
                code = ctypes.c_ulong(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    # 子进程已退出但父进程未 wait 时是僵尸, os.kill(pid, 0) 仍成功,
    # 会误判"运行中"直到轮询超时。先 WNOHANG 收割本进程的子进程。
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except (ChildProcessError, OSError):
        pass
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def resolve_in_workspace_stub():  # 占位: 下方真实引用
    pass


def _load(workspace_root: str, jid: str) -> tuple[str, dict]:
    import re as _re
    if not _re.fullmatch(r"\d{6}-[0-9a-f]{12}", str(jid)):
        raise ToolError(f"job 不存在: {jid}")
    d = os.path.join(_jobs_root(workspace_root), jid)
    jp = os.path.join(d, "job.json")
    if not os.path.exists(jp):
        raise ToolError(f"job 不存在: {jid}")
    import json as _json
    with open(jp, encoding="utf-8") as f:
        return d, _json.load(f)


@tool("shell.poll",
      "查询后台 shell 任务的运行状态与输出尾部。",
      args={"job": ("str", True), "tail": ("int", False)},
      risk="low", side_effects=False, approval="never", idempotent=True)
def poll(workspace_root: str, args: dict) -> str:
    jid = str(args["job"])
    d, meta = _load(workspace_root, jid)
    running = _pid_alive(meta["pid"])
    tail = max(200, min(int(args.get("tail", MAX_TAIL)), MAX_TAIL))

    def _tail(name):
        p = os.path.join(d, name)
        if not os.path.exists(p):
            return ""
        # Windows: 后台进程还开着 out.log 写时, 读可能 sharing violation
        # (PermissionError); 轮询不能因此崩, 短暂重试后返回空等下一轮
        for attempt in range(10):
            try:
                # 只读尾部: 全量 read 时后台 yes 类命令的巨型日志会 OOM
                with open(p, "rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    size = fh.tell()
                    fh.seek(max(0, size - tail * 4))
                    data = fh.read().decode("utf-8", errors="replace")
                return data[-tail:]
            except PermissionError:
                time.sleep(min(0.05 * (attempt + 1), 0.5))
            except OSError:
                return ""
        return ""

    parts = [f"[shell.poll] job={jid} · {'运行中' if running else '已结束'} · "
             f"命令: {meta['command'][:120]}"]
    o, e = _tail("out.log"), _tail("err.log")
    if not running and not o and not e:
        # 进程刚退出但输出还没刷盘(Windows 缓冲/杀毒扫描): 短暂重读,
        # 免得报"已结束但没输出"让调用方误判
        for _ in range(10):
            time.sleep(0.1)
            o, e = _tail("out.log"), _tail("err.log")
            if o or e:
                break
    if o:
        parts.append("[stdout 尾部]" + NL + o)
    if e:
        parts.append("[stderr 尾部]" + NL + e)
    if not o and not e and running:
        parts.append("(尚无输出)")
    return chr(10).join(parts)


def resolve_in_workspace(workspace_root: str, rel: str, must_exist: bool = False):
    from .workspace import resolve_in_workspace as _riv
    return _riv(workspace_root, rel, must_exist)

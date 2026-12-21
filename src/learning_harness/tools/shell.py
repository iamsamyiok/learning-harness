# -*- coding: utf-8 -*-
"""shell — shell.run 工具(TOOL-010 威胁建模的落地形态, 2026-12-13 用户令"成为通用 Agent")。

安全架构(边界从"没有 shell"改为"shell 全部走闸"):
- approval="always": dangerous/all 策略下**逐次人工批准**; yolo 仅限隔离环境
- PolicyEngine 对 "command" 参数做危险模式兜底检查(v1 预留的插槽)
- **子进程环境脱敏**: vault 密钥绝不进入子进程环境(防 echo %KEY% / env 泄漏)
- cwd 钉在工作区(subdir 参数受工作区校验); 超时自动终止并返回已获输出
- 输出截断防炸上下文; 每次调用照常入事件时间线(审计)
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys

from .workspace import tool, resolve_in_workspace

MAX_OUTPUT = 4000          # stdout/stderr 各自截断上限
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 110   # executor 总闸默认 120s, 工具自身超时必须先到
_KEEP = {"PATH", "PATHEXT", "PSMODULEPATH", "PROCESSOR_ARCHITEW6432",
         "SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP", "COMSPEC", "WINDIR",
         "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES",
         "PROGRAMDATA", "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS",
         "OS", "PROCESSOR_ARCHITECTURE", "USERNAME", "COMPUTERNAME",
         "LANG", "LC_ALL", "PYTHONUTF8", "TERM", "SHELL", "PWD", "OLDPWD", "VIRTUAL_ENV"}


def _secret_names() -> set[str]:
    """vault + 用户级 env 里的密钥变量名(按名称特征识别, 不看值)。"""
    names: set[str] = set()
    try:
        from ..core.config import keys_path
        p = keys_path()
        if os.path.exists(p):
            for line in open(p, encoding="utf-8-sig", errors="ignore"):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    names.add(line.split("=", 1)[0].strip())
    except Exception:
        pass
    for k in os.environ:
        if re.match(r".*(KEY|TOKEN|SECRET|PASSWORD|PASSWD).*", k, re.I):
            names.add(k)
    return names


def _child_env() -> dict:
    """脱敏后的子进程环境: 移除一切密钥类变量; 允许清单内的系统变量保留。"""
    env = dict(os.environ)
    for k in _secret_names():
        env.pop(k, None)
    env["PYTHONUTF8"] = "1"  # 子进程 Python 输出 UTF-8, 与本层 utf-8 解码对齐(治 cmd 代码页乱码)
    return {k: v for k, v in env.items() if k in _KEEP or not re.match(
        r".*(KEY|TOKEN|SECRET|PASSWORD|PASSWD).*", k, re.I)}


def _translate_python(command: str, os_name: str | None = None) -> str:
    """Windows 上模型常写 python3, 但官方安装通常只有 python/py(或 Store 占位符
    弹商店/秒退)。命令以 python3/python 开头时换成本进程解释器, 真能跑。
    只动命令开头第一个词, 不碰参数里的 python 字样。"""
    if (os_name or os.name) != "nt":
        return command
    m = re.match(r"^(\s*)(?:python3(?:\.exe)?|python(?:\.exe)?)(?=\s|$)", command, re.I)
    if not m:
        return command
    return f'{m.group(1)}"{sys.executable}"' + command[m.end():]


def _clip(text: str) -> str:
    if len(text) > MAX_OUTPUT:
        return text[:MAX_OUTPUT] + f"\n[…已截断, 共 {len(text)} 字符…]"
    return text


_LONG_RUNNING = [
    (r"http\.server|SimpleHTTPServer", "起网页服务器"),
    (r"\buvicorn\b|\bgunicorn\b|flask\s+run|django.*runserver", "起网页服务器"),
    (r"\b(npm|yarn|pnpm)\s+(run\s+)?(dev|start|serve)\b|\bvite\b|next\s+dev", "起开发服务器"),
    (r"tail\s+-[a-z]*f|\bwatch\s|ping\s+-t|while\s+(true|:)", "长驻不退出"),
]

def _long_running_reason(command: str) -> str:
    for pat, label in _LONG_RUNNING:
        if re.search(pat, command, re.I):
            return label
    return ""

@tool("shell.run",
      "在工作区目录执行一条 shell 命令(cmd/POSIX), 返回退出码与输出。用于通用任务(构建、"
      "脚本、查询系统信息等)。风险最高: 每次执行都需人工批准(除非所在环境为 yolo); "
      "子进程环境中不含任何密钥; 超时自动终止。",
      args={"command": ("str", True), "subdir": ("str", False), "timeout_s": ("int", False)},
      risk="high", side_effects=True, approval="always", idempotent=False)
def run(workspace_root: str, args: dict) -> str:
    command = str(args["command"])
    reason = _long_running_reason(command)
    if reason:
        # 0.14.1: 长驻命令会卡死任务(用户实测 http.server 卡 138 秒)。
        # 打开网页不需要起服务器: 界面会自动给生成文件预览链接。
        try:
            from ..core.logsys import log_event
            log_event("tool", "WARN", f"拦截长驻命令({reason}): {command[:120]}",
                      code="SHELL_LONG_RUNNING_BLOCKED")
        except Exception:
            pass
        from .workspace import ToolError
        raise ToolError(
            f"这个命令会{reason}、一直不退出, 已拦截, 没有执行。"
            "想让用户看生成的网页/文件不用起服务器: 文件写好后界面会自动给出"
            "可点击的预览链接, 你在回复里告诉用户点链接打开即可。"
            "也不要声称没有浏览器打不开。")
    command = _translate_python(command)
    timeout_s = max(1, min(int(args.get("timeout_s", DEFAULT_TIMEOUT)), MAX_TIMEOUT))
    cwd = workspace_root
    if args.get("subdir"):
        cwd = str(resolve_in_workspace(workspace_root, args["subdir"], must_exist=True))

    timed_out = False
    popen_kw = {}
    if os.name == "posix":
        popen_kw["start_new_session"] = True  # 独立进程组, 超时整组终止不残留
    elif os.name == "nt":
        popen_kw["creationflags"] = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                                     | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = subprocess.Popen(command, shell=True, cwd=cwd, env=_child_env(),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", **popen_kw)
    try:
        out, err = proc.communicate(timeout=timeout_s)
        exit_code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        exit_code = -1
        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            else:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, timeout=10)
        except Exception:
            proc.kill()
        try:
            out, err = proc.communicate(timeout=10)
        except Exception:
            out, err = "", ""
        try:
            from ..core.logsys import log_event
            log_event("tool", "WARN",
                      f"命令超时 {timeout_s}s 已终止整个进程组: {command[:120]}",
                      code="SHELL_TIMEOUT")
        except Exception:
            pass
    out, err = out or "", err or ""

    parts = [f"[shell exit code: {exit_code}" + (
        f" · 超时已自动终止(命令超过 {timeout_s} 秒没结束, 没有残留进程)。"
        "如果它是在起服务器/长驻运行, 不要再试: 生成文件界面会自动给预览链接]" if timed_out else "]")]
    if out.strip():
        parts.append("[stdout]\n" + _clip(out.strip()))
    if err.strip():
        parts.append("[stderr]\n" + _clip(err.strip()))
    if not out.strip() and not err.strip():
        parts.append("(无输出)")
    return "\n".join(parts)

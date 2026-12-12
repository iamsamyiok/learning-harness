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
import subprocess

from .workspace import tool, resolve_in_workspace

MAX_OUTPUT = 4000          # stdout/stderr 各自截断上限
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 110   # executor 总闸默认 120s, 工具自身超时必须先到
_KEEP = {"PATH", "PATHEXT", "PSMODULEPATH", "PROCESSOR_ARCHITEW6432",
         "SYSTEMROOT", "SYSTEMDRIVE", "TEMP", "TMP", "COMSPEC", "WINDIR",
         "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES",
         "PROGRAMDATA", "COMMONPROGRAMFILES", "NUMBER_OF_PROCESSORS",
         "OS", "PROCESSOR_ARCHITECTURE", "USERNAME", "COMPUTERNAME",
         "LANG", "LC_ALL", "TERM", "SHELL", "PWD", "OLDPWD", "VIRTUAL_ENV"}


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
    return {k: v for k, v in env.items() if k in _KEEP or not re.match(
        r".*(KEY|TOKEN|SECRET|PASSWORD|PASSWD).*", k, re.I)}


def _clip(text: str) -> str:
    if len(text) > MAX_OUTPUT:
        return text[:MAX_OUTPUT] + f"\n[…已截断, 共 {len(text)} 字符…]"
    return text


@tool("shell.run",
      "在工作区目录执行一条 shell 命令(cmd/POSIX), 返回退出码与输出。用于通用任务(构建、"
      "脚本、查询系统信息等)。风险最高: 每次执行都需人工批准(除非所在环境为 yolo); "
      "子进程环境中不含任何密钥; 超时自动终止。",
      args={"command": ("str", True), "subdir": ("str", False), "timeout_s": ("int", False)},
      risk="high", side_effects=True, approval="always", idempotent=False)
def run(workspace_root: str, args: dict) -> str:
    command = str(args["command"])
    timeout_s = max(1, min(int(args.get("timeout_s", DEFAULT_TIMEOUT)), MAX_TIMEOUT))
    cwd = workspace_root
    if args.get("subdir"):
        cwd = str(resolve_in_workspace(workspace_root, args["subdir"], must_exist=True))

    timed_out = False
    try:
        proc = subprocess.run(command, shell=True, cwd=cwd, env=_child_env(),
                              capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout_s)
        exit_code, out, err = proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = -1

        def _s(x):
            if x is None:
                return ""
            return x.decode(errors="replace") if isinstance(x, bytes) else str(x)
        out, err = _s(e.stdout), _s(e.stderr)

    parts = [f"[shell exit code: {exit_code}" + (" · 超时已自动终止]" if timed_out else "]")]
    if out.strip():
        parts.append("[stdout]\n" + _clip(out.strip()))
    if err.strip():
        parts.append("[stderr]\n" + _clip(err.strip()))
    if not out.strip() and not err.strip():
        parts.append("(无输出)")
    return "\n".join(parts)

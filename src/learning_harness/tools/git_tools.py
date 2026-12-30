# -*- coding: utf-8 -*-
"""git_tools — 只读 git 工具(0.19.0 对标 Claude Code 工具生态)。

只读: status/diff/log。写操作仍走 shell.run 的审批与信任区规则,
不新开绕过通道。输出截断, 非仓库人话报错。
"""
from __future__ import annotations

import subprocess

from .workspace import ToolError, tool

_CAP = 8000


def _git(workspace_root: str, argv: list[str]) -> str:
    # 有界流式读 + 环境脱敏 + 关 stdin: 巨型 diff 全量载入可 OOM,
    # 仓库 hooks/fsmonitor 不应拿到密钥环境(同 shell.run 规则)
    from .shell import _child_env, drain_capped
    try:
        proc = subprocess.Popen(
            ["git", "-C", workspace_root, *argv],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=_child_env())
    except FileNotFoundError:
        raise ToolError("这台机器没装 git, 无法查看版本状态") from None
    import threading
    bufs: dict[str, list] = {"out": [], "err": []}
    totals = {"out": 0, "err": 0}
    cap = _CAP * 4

    threads = [threading.Thread(target=drain_capped,
                                 args=(proc.stdout, bufs, totals, "out", cap),
                                 daemon=True),
               threading.Thread(target=drain_capped,
                                 args=(proc.stderr, bufs, totals, "err", cap),
                                 daemon=True)]
    for t in threads:
        t.start()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        raise ToolError("git 查看超时(15 秒), 已放弃") from None
    for t in threads:
        t.join(timeout=5)
    stdout = b"".join(bufs["out"]).decode("utf-8", errors="replace")
    stderr = b"".join(bufs["err"]).decode("utf-8", errors="replace")
    if proc.returncode != 0:
        err = (stderr or stdout or "").strip()
        if "not a git repository" in err:
            raise ToolError("工作文件夹还不是 git 仓库, 没有版本状态可看")
        raise ToolError(f"git 执行失败: {err[:300]}")
    out = stdout.strip()
    if len(out) > _CAP or totals["out"] > cap:
        out = out[:_CAP] + f"\n…(已截断, 共约 {totals['out']} 字节)"
    return out or "(无输出)"


@tool("git.status", "git 状态: 分支+改动清单(只读)。",
      args={}, risk="low", side_effects=False, approval="never", idempotent=True)
def git_status(workspace_root, args):
    branch = _git(workspace_root, ["branch", "--show-current"])
    short = _git(workspace_root, ["status", "--short"])
    return f"分支: {branch}\n改动:\n{short}"


@tool("git.diff", "未提交 diff(只读, path 限定)。",
      args={"path": ("str", False)}, risk="low", side_effects=False,
      approval="never", idempotent=True)
def git_diff(workspace_root, args):
    argv = ["diff", "--stat"]
    detail = ["diff"]
    if args.get("path"):
        argv += ["--", args["path"]]
        detail += ["--", args["path"]]
    return _git(workspace_root, argv) + "\n\n" + _git(workspace_root, detail)


@tool("git.log", "最近提交(只读, limit 默认 10)。",
      args={"limit": ("int", False)}, risk="low", side_effects=False,
      approval="never", idempotent=True)
def git_log(workspace_root, args):
    limit = max(1, min(int(args.get("limit") or 10), 50))
    return _git(workspace_root,
                ["log", f"-{limit}", "--oneline", "--decorate", "--date=short",
                 "--format=%h %ad %s"])

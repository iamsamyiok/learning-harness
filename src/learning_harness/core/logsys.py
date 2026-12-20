# -*- coding: utf-8 -*-
"""logsys — 结构化日志(0.13.0): 出错时能定位到环节, 方便用户贴给 Muse 排查。

纪律: 日志绝不记录 Key 原文 / Authorization 头; 写入前统一脱敏
(key 形态、Bearer、个人主目录路径)。日志本身出错绝不拖垮主流程。
位置: ~/.learning-harness/logs/YYYY-MM-DD.log, 单文件超限轮转, 只留最近若干天。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path

from .config import app_dir

# 环节: 启动/配置/模型调用/工具执行/验收/学习合同/界面请求/系统
STAGES = {
    "startup": "启动", "config": "配置", "model": "模型调用", "tool": "工具执行",
    "acceptance": "验收", "learning": "学习合同", "ui": "界面请求", "system": "系统",
    "session": "对话",
}
LEVELS = ("DEBUG", "INFO", "WARN", "ERROR")
MAX_BYTES = 2_000_000          # 单文件上限, 超过轮转为 .1
KEEP_DAYS = 14
_lock = threading.Lock()

_SECRET_PATTERNS = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer ***"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"\bghp_[A-Za-z0-9]{8,}"), "ghp_***"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{8,}"), "github_pat_***"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)"
                r"(\s*[:=]\s*)[^\s,;\"']+"), r"\1\2***"),
    (re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"), "***"),  # 长随机串疑似密钥
]


def redact(text) -> str:
    """脱敏: 密钥形态打码, 个人主目录路径缩成 ~。"""
    s = str(text if text is not None else "")
    for pat, repl in _SECRET_PATTERNS:
        s = pat.sub(repl, s)
    home = str(Path.home())
    if home and home in s:
        s = s.replace(home, "~")
    return s


def logs_dir() -> Path:
    env = os.environ.get("LEARNING_HARNESS_LOGS")
    return Path(env).expanduser() if env else app_dir() / "logs"


def _today_file() -> Path:
    return logs_dir() / f"{datetime.now():%Y-%m-%d}.log"


def _prune() -> None:
    try:
        cutoff = datetime.now() - timedelta(days=KEEP_DAYS)
        for f in logs_dir().glob("*.log*"):
            try:
                if datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                    f.unlink()
            except OSError:
                pass
    except OSError:
        pass


def log_event(stage: str, level: str, message: str, code: str = "",
              context: dict | None = None) -> None:
    """写一条结构化日志。任何失败都吞掉——日志不能成为新的故障源。"""
    try:
        entry = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "level": level if level in LEVELS else "INFO",
            "stage": stage if stage in STAGES else "system",
            "stage_label": STAGES.get(stage, "系统"),
            "code": redact(code)[:80],
            "message": redact(message)[:500],
        }
        if context:
            entry["context"] = {str(k)[:40]: redact(v)[:300]
                                for k, v in list(context.items())[:12]}
        line = json.dumps(entry, ensure_ascii=False)
        with _lock:
            d = logs_dir()
            d.mkdir(parents=True, exist_ok=True)
            f = _today_file()
            try:
                if f.exists() and f.stat().st_size > MAX_BYTES:
                    f.replace(f.with_suffix(".log.1"))
            except OSError:
                pass
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
            _prune()
    except Exception:
        pass


def read_recent(limit: int = 200, level: str | None = None,
                stage: str | None = None) -> list[dict]:
    """读最近日志(新→旧), 可按级别/环节筛选。坏行跳过, 不崩。"""
    out: list[dict] = []
    try:
        files = sorted(logs_dir().glob("*.log"), reverse=True)
    except OSError:
        return out
    for f in files:
        try:
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            try:
                e = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if level and e.get("level") != level:
                continue
            if stage and e.get("stage") != stage:
                continue
            out.append(e)
            if len(out) >= max(1, min(int(limit), 1000)):
                return out
    return out


def recent_errors(limit: int = 5) -> list[dict]:
    return read_recent(limit=limit, level="ERROR")


def export_text(limit: int = 500) -> str:
    """导出脱敏日志包(纯文本), 用户可整段贴给 Muse 排查。"""
    from .. import __version__
    lines = [f"learning-harness 排查日志包 · 版本 {__version__} · "
             f"导出于 {datetime.now():%Y-%m-%d %H:%M:%S}",
             "（已脱敏: 不含 Key / 令牌 / 个人路径）", ""]
    for e in reversed(read_recent(limit=limit)):
        ctx = e.get("context") or {}
        ctx_s = " ".join(f"{k}={v}" for k, v in ctx.items())
        lines.append(f"{e.get('time','')} [{e.get('level','')}] "
                     f"[{e.get('stage_label','')}] {e.get('code','')} "
                     f"{e.get('message','')} {ctx_s}".rstrip())
    return redact("\n".join(lines)) + "\n"

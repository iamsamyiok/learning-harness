# -*- coding: utf-8 -*-
"""core.update — 界面版本更新(0.15.1)。

只从 PyPI 官方源检查/更新; 更新命令固定, 不接受任何用户输入拼接。
检查失败(无网络等)静默降级为人话提示, 不阻塞使用。
更新前备份配置与数据目录关键文件, 更新不丢配置记忆。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
import uuid

from .. import __version__
from .logsys import log_event

PYPI_JSON_URL = "https://pypi.org/pypi/learning-harness/json"
PYPI_INDEX_URL = "https://pypi.org/simple"
MANUAL_COMMAND = "pip install -U learning-harness"


def parse_version(v: str) -> tuple[int, ...]:
    """'0.15.1' → (0,15,1); 非数字段按 0, 保证可比较不崩。"""
    parts = []
    for seg in re.split(r"[.\-+_]", str(v or "").strip()):
        m = re.match(r"\d+", seg)
        parts.append(int(m.group()) if m else 0)
    return tuple(parts) or (0,)


def _fetch_pypi(timeout_s: float = 5.0) -> dict:
    req = urllib.request.Request(
        PYPI_JSON_URL, headers={"User-Agent": f"learning-harness/{__version__}"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 固定官方地址
        return json.loads(resp.read().decode("utf-8", "replace"))


def check_update(current: str | None = None, fetcher=None) -> dict:
    """检查 PyPI 最新版。无网络/解析失败 → ok=False + 人话原因, 不抛异常。"""
    cur = current or __version__
    base = {"current_version": cur, "latest_version": None,
            "update_available": False, "notes": "", "ok": False,
            "message": "", "manual_command": MANUAL_COMMAND}
    try:
        data = (fetcher or _fetch_pypi)()
        info = data.get("info") or {}
        latest = str(info.get("version") or "").strip()
        if not latest:
            raise ValueError("PyPI 响应缺少版本号")
    except Exception as exc:  # 无网络静默: 界面不报错打扰, 只给人话状态
        log_event("update", "WARN", f"检查更新失败: {type(exc).__name__}",
                  code="UPDATE_CHECK_FAILED")
        base["message"] = "暂时连不上更新服务器, 不影响使用, 稍后再试。"
        return base
    base.update(ok=True, latest_version=latest,
                notes=str(info.get("summary") or "").strip())
    if parse_version(latest) > parse_version(cur):
        base["update_available"] = True
        base["message"] = f"有新版本 {latest}, 点「立即更新」就能升级。"
        log_event("update", "INFO", f"发现新版本 {latest}(当前 {cur})",
                  code="UPDATE_AVAILABLE")
    else:
        base["message"] = f"已经是最新版本 {cur}。"
    return base


def _copy_with_retry(src: str, dst: str, attempts: int = 20) -> None:
    """复制文件, Windows sharing violation(文件正被打开)时短暂重试。

    数据库文件更新时正被本进程打开, Windows 上 copy2 易抛 PermissionError;
    重试等锁释放, 最后降级 copyfile(不复制元数据, 少一个失败面)。
    """
    last: OSError | None = None
    for i in range(attempts):
        try:
            shutil.copy2(src, dst)
            return
        except PermissionError as exc:  # Windows 文件锁, 等一等再试
            last = exc
            time.sleep(min(0.05 * (i + 1), 0.5))
        except OSError:
            break
    try:
        shutil.copyfile(src, dst)
    except OSError:
        if last is not None:
            raise last
        raise


def _backup_before_update(home_dir: str, data_dir: str,
                          config_path: str | None) -> str:
    """备份配置与数据目录关键文件(config/keys/数据库/schedules)。"""
    # uuid+pid 保证同秒多次备份不撞同一目录: Windows 系统时钟分辨率粗
    # (约 15ms 一跳), time_ns 取微秒段同 tick 内完全相同, 不能靠它唯一化
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = os.path.join(home_dir, "backups",
                        f"pre-update-{stamp}-{os.getpid()}-{uuid.uuid4().hex[:8]}")
    os.makedirs(dest, exist_ok=True)
    candidates = []
    if config_path:
        candidates.append(config_path)
    candidates += [os.path.join(home_dir, "config.json"),
                   os.path.join(home_dir, "keys.env")]
    if data_dir and os.path.isdir(data_dir):
        for name in sorted(os.listdir(data_dir)):
            # .db-wal/.db-shm 一并备份, 否则 WAL 未落盘数据备份不一致
            if name.endswith((".db", ".json", ".db-wal", ".db-shm")):
                candidates.append(os.path.join(data_dir, name))
    seen = set()
    used_names: set[str] = set()
    for src in candidates:
        real = os.path.abspath(src)
        if real in seen or not os.path.isfile(src):
            continue
        seen.add(real)
        name = os.path.basename(src)
        if name in used_names:  # 同名不同目录: 加序号, 不互相覆盖
            stem, ext = os.path.splitext(name)
            n = 2
            while f"{stem}-{n}{ext}" in used_names:
                n += 1
            name = f"{stem}-{n}{ext}"
        used_names.add(name)
        try:
            _copy_with_retry(src, os.path.join(dest, name))
        except OSError as exc:
            log_event("update", "WARN", f"备份 {os.path.basename(src)} 失败: {exc}",
                      code="UPDATE_BACKUP_WARN")
    log_event("update", "INFO", "更新前备份完成", code="UPDATE_BACKUP")
    return dest


def _default_runner(cmd: list[str]) -> tuple[int, str]:
    # encoding 固定 utf-8+replace: Windows 默认 cp1252/cp936 解 pip 输出
    # (含中文路径)会 UnicodeDecodeError; CREATE_NO_WINDOW 免弹黑窗口
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace",
                          timeout=600, check=False, **kwargs)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def apply_update(home_dir: str, data_dir: str, config_path: str | None = None,
                 runner=None) -> dict:
    """一键更新: 固定命令 pip install -U, 只走 PyPI 官方源。"""
    backup_dir = _backup_before_update(home_dir, data_dir, config_path)
    cmd = [sys.executable, "-m", "pip", "install", "-U", "learning-harness",
           "--index-url", PYPI_INDEX_URL]
    log_event("update", "INFO", "开始一键更新", code="UPDATE_START")
    try:
        code, output = (runner or _default_runner)(cmd)
    except subprocess.TimeoutExpired:
        log_event("update", "ERROR", "更新超时", code="UPDATE_TIMEOUT")
        return {"ok": False, "backup_dir": backup_dir,
                "message": "更新超时了, 网络可能太慢。配置和记忆已备份, "
                           f"可以稍后重试, 或手动运行: {MANUAL_COMMAND}",
                "manual_command": MANUAL_COMMAND}
    except OSError as exc:
        log_event("update", "ERROR", f"更新启动失败: {exc}", code="UPDATE_FAILED")
        return {"ok": False, "backup_dir": backup_dir,
                "message": f"更新没启动起来。可以手动运行: {MANUAL_COMMAND}",
                "manual_command": MANUAL_COMMAND}
    tail = "\n".join(str(output).splitlines()[-8:])[:1500]
    if code == 0:
        log_event("update", "INFO", "更新成功, 待重启生效", code="UPDATE_OK")
        return {"ok": True, "backup_dir": backup_dir, "output_tail": tail,
                "message": "更新成功! 关掉这个页面, 重新运行 "
                           "learning-harness serve 就能用新版本。配置和记忆都保留着。",
                "manual_command": MANUAL_COMMAND}
    log_event("update", "ERROR", f"更新失败 exit={code}", code="UPDATE_FAILED")
    return {"ok": False, "backup_dir": backup_dir, "output_tail": tail,
            "message": "更新失败, 常见原因是网络或权限。配置和记忆已备份, "
                       f"可以手动运行: {MANUAL_COMMAND}",
            "manual_command": MANUAL_COMMAND}

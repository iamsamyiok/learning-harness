# -*- coding: utf-8 -*-
"""fsutil — Windows 友好的原子写。

Windows 上 os.replace 目标被杀毒/索引/另一个句柄短暂占用时抛
PermissionError(sharing violation), Linux 上几乎不会。所有原子写
(config / schedules / 工作区文件 / 运行快照)统一走这里:
tmp 名 pid+uuid 唯一化(不靠时钟, Windows 时钟分辨率粗会同 tick 撞名),
replace 遇 PermissionError 退避重试(总窗口约 8 秒, 覆盖杀毒扫描),
失败清理 tmp 不留垃圾。
"""
from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

_ATTEMPTS = 20


def _backoff(attempt: int) -> float:
    return min(0.05 * (attempt + 1), 0.5)


def replace_with_retry(src, dst, attempts: int = _ATTEMPTS) -> None:
    """os.replace + Windows 文件锁退避重试。最后一次仍失败才抛。"""
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(_backoff(attempt))


def atomic_write_bytes(target, data: bytes) -> None:
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(
        f"{target.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.lh-tmp")
    try:
        tmp.write_bytes(data)
        replace_with_retry(tmp, target)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def atomic_write_text(target, text: str) -> None:
    # newline 固定 \n: Windows 默认文本模式会写 CRLF, 跨平台内容不一致
    atomic_write_bytes(target, text.encode("utf-8"))

# -*- coding: utf-8 -*-
"""backup — 备份与恢复(§17.1): 备份可校验; 损坏/不完整的备份绝不覆盖现有数据库。"""
from __future__ import annotations

import datetime
import hashlib
import os
import shutil
import sqlite3
from pathlib import Path

from ..core import errors
from .database import Database, MIGRATIONS


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_backup(path: str, expected_sha256: str | None = None) -> dict:
    """校验: 文件存在、sha256 一致(若给定期望值)、是完整 SQLite 库、含 schema_migrations。"""
    if not os.path.isfile(path):
        raise errors.BACKUP_INVALID(f"备份文件不存在: {path}")
    digest = file_sha256(path)
    if expected_sha256 and digest != expected_sha256:
        raise errors.BACKUP_INVALID("备份文件校验和不匹配")
    try:
        # Path.as_uri 正确处理 Windows 盘符/反斜杠与空格/# 等特殊字符;
        # 手拼 f"file:{path}" 在 Windows 路径下会解析失败或打开错误文件。
        conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as e:
        raise errors.BACKUP_INVALID(f"无法打开备份: {e}")
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise errors.BACKUP_INVALID(f"备份完整性检查失败: {integrity}")
        has_schema = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if not has_schema:
            raise errors.BACKUP_INVALID("备份不是 learning-harness 数据库(缺 schema_migrations)")
        # 新版程序的备份不能用旧版恢复: 覆盖后 migrate 必然失败, 必须在覆盖前拦下
        row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        if row and row[0] is not None and row[0] > len(MIGRATIONS):
            raise errors.BACKUP_INVALID(
                f"备份来自更新版本的 learning-harness(schema {row[0]} > "
                f"本程序支持的 {len(MIGRATIONS)}), 请先升级程序再恢复")
    except sqlite3.DatabaseError as e:
        raise errors.BACKUP_INVALID(f"备份不是有效的 SQLite 文件: {e}")
    finally:
        conn.close()
    return {"path": path, "sha256": digest, "size": os.path.getsize(path)}


class BackupManager:
    def __init__(self, db: Database, backup_dir: str):
        self.db = db
        self.backup_dir = backup_dir
        os.makedirs(backup_dir, exist_ok=True)

    def backup(self) -> dict:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")  # 微秒防同秒覆盖
        path = os.path.join(self.backup_dir, f"harness-{stamp}.db")
        dest = sqlite3.connect(path)
        with dest:
            self.db.conn.backup(dest)  # 在线备份, 包含 WAL 中已提交内容
        dest.close()
        info = verify_backup(path)
        with open(path + ".sha256", "w", encoding="utf-8") as f:
            f.write(info["sha256"])
        return info

    def restore(self, path: str) -> dict:
        """恢复前先校验; 无论如何都先把当前库另存一份, 保证可回退。"""
        expected = None
        if os.path.isfile(path + ".sha256"):
            expected = open(path + ".sha256", encoding="utf-8").read().strip()
        info = verify_backup(path, expected)
        pre = self.db.path + f".pre-restore-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}"
        self.db.conn.commit()
        try:  # 先把 WAL 落盘, 副本才是完整可回退的库
            self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
        shutil.copy2(self.db.path, pre)
        self.db.close()

        def _rollback() -> None:
            # 恢复任何一步失败都回到恢复前库并重新打开, 不留关闭/半覆盖状态
            for suffix in ("-wal", "-shm"):
                side = self.db.path + suffix
                if os.path.exists(side):
                    os.remove(side)
            shutil.copy2(pre, self.db.path)
            self.db.reopen()

        try:
            for suffix in ("-wal", "-shm"):  # 先清旧 WAL, 避免旧日志套到恢复的库上
                side = self.db.path + suffix
                if os.path.exists(side):
                    os.remove(side)
            shutil.copy2(path, self.db.path)  # 校验已通过, 这里才会覆盖
            self.db.reopen()  # reopen 内含 migrate: 旧备份自动升级到当前 schema
        except Exception as e:
            _rollback()
            raise errors.DATABASE_ERROR(
                f"恢复失败, 已回退到恢复前数据库(副本: {pre}): {e}") from e
        if not self.db.integrity_ok():
            self.db.close()
            _rollback()
            raise errors.BACKUP_INVALID("恢复后完整性检查失败, 已回退到恢复前数据库")
        return {"restored_from": path, "sha256": info["sha256"], "previous_db_saved_as": pre}

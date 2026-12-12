# l7_env/snapshot.py — L7 环境状态: WorkspaceSnapshot + GitRef(只读起步)
from __future__ import annotations

import hashlib
import os
from pathlib import Path


class WorkspaceSnapshot:
    """L7 环境状态快照: 外部文件/依赖/测试状态的只读记录。"""

    def __init__(self, workspace_root: str):
        self.root = workspace_root

    def capture(self, max_files: int = 100) -> dict:
        """采集工作区快照: 文件清单+大小+关键内容 hash。"""
        files = []
        total_bytes = 0
        root = Path(self.root).resolve()
        for r, ds, fs in os.walk(root):
            ds[:] = [d for d in ds if d not in (".git", "node_modules", "__pycache__", ".venv", "target")]
            for f in fs[:max_files]:
                p = Path(r) / f
                try:
                    content_hash = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                    files.append({"path": str(p.relative_to(root)), "size": p.stat().st_size,
                                  "sha256_16": content_hash})
                    total_bytes += p.stat().st_size
                except (OSError, PermissionError):
                    pass
        return {"root": str(root), "file_count": len(files), "total_bytes": total_bytes, "files": files[:max_files]}

    def git_ref(self) -> dict | None:
        """当前 git commit(如果在 repo 内)。"""
        import subprocess
        try:
            r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.root,
                               capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                return {"git_head": r.stdout.strip()[:12]}
        except Exception:
            pass
        return None

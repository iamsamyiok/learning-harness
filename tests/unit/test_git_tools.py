# -*- coding: utf-8 -*-
"""git 只读工具: 巨型 diff 有界读不全量载入, 非仓库人话报错。"""
import subprocess

import pytest

from learning_harness.tools import git_tools
from learning_harness.tools.workspace import ToolError


def _init_repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.email", "t@t"],
                   check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "user.name", "t"],
                   check=True)


def test_git_diff_huge_capped(tmp_path):
    _init_repo(tmp_path)
    f = tmp_path / "big.txt"
    f.write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "init"],
                   check=True)
    f.write_text("x" * 5_000_000 + "\n", encoding="utf-8")
    out = git_tools.git_diff(str(tmp_path), {})
    assert "已截断" in out and "字节" in out
    assert len(out) < 20000


def test_git_not_repo_human_error(tmp_path):
    with pytest.raises(ToolError, match="不是 git 仓库"):
        git_tools.git_status(str(tmp_path), {})

# -*- coding: utf-8 -*-
"""workspace.edit / workspace.grep 测试: 唯一性闸/审批语义/grep 跳二进制与上限。"""
import os

import pytest

from learning_harness.tools.workspace import ToolError, edit_file, grep_files
from learning_harness.tools.registry import ToolRegistry
from learning_harness.harness.policy_engine import PolicyEngine


def _write(tmp_path, name, content):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return p


def test_edit_requires_existing_file(tmp_path):
    with pytest.raises(ToolError, match="未找到|不存在|must"):
        edit_file(str(tmp_path), {"path": "nope.txt", "old_string": "a", "new_string": "b"})


def test_edit_old_not_found(tmp_path):
    _write(tmp_path, "f.txt", "hello world")
    with pytest.raises(ToolError, match="未找到"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "xyz", "new_string": "b"})


def test_edit_not_unique_rejected(tmp_path):
    _write(tmp_path, "f.txt", "a b a b a")
    with pytest.raises(ToolError, match="不是唯一匹配"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "a", "new_string": "z"})
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "a b a b a"  # 文件未动


def test_edit_replaces_once(tmp_path):
    _write(tmp_path, "f.txt", "alpha beta\ngamma alpha")
    out = edit_file(str(tmp_path), {"path": "f.txt", "old_string": "gamma alpha",
                                    "new_string": "Γ α"})
    assert "1 处替换" in out
    assert (tmp_path / "f.txt").read_text(encoding="utf-8") == "alpha beta\nΓ α"


def test_edit_empty_old_rejected(tmp_path):
    _write(tmp_path, "f.txt", "x")
    with pytest.raises(ToolError, match="old_string 不能为空"):
        edit_file(str(tmp_path), {"path": "f.txt", "old_string": "", "new_string": "y"})


def test_edit_approval_semantics(tmp_path):
    """镜像真实装配: 危险策略下修改已存在文件=审批(与覆盖同语义); yolo 放行。"""
    _write(tmp_path, "f.txt", "content")
    reg = ToolRegistry(str(tmp_path))
    meta = {t["name"]: {"approval": t["approval"]} for t in reg.specs()}
    pe = PolicyEngine(str(tmp_path), "dangerous", tool_meta=meta)
    d = pe.decide("workspace.edit", {"path": "f.txt", "old_string": "c", "new_string": "C"})
    assert d.decision == "approval_required"
    pe2 = PolicyEngine(str(tmp_path), "yolo", tool_meta=meta)
    assert pe2.decide("workspace.edit", {"path": "f.txt", "old_string": "c",
                                         "new_string": "C"}).decision == "allow"


def test_grep_basic(tmp_path):
    _write(tmp_path, "a.md", "first line\n搜索目标在这里\nthird")
    out = grep_files(str(tmp_path), {"pattern": "搜索目标"})
    assert "a.md:2:" in out and "搜索目标在这里" in out


def test_grep_skips_binary_and_dirs(tmp_path):
    (tmp_path / "bin.dat").write_bytes("搜索目标\x00binary".encode("utf-8"))
    d = tmp_path / "node_modules"; d.mkdir()
    (d / "x.txt").write_text("搜索目标", encoding="utf-8")
    out = grep_files(str(tmp_path), {"pattern": "搜索目标"})
    assert "bin.dat" not in out and "node_modules" not in out
    assert "无匹配" in out                                # 只剩二进制和被跳过的目录


def test_grep_glob_filter_and_cap(tmp_path):
    for i in range(5):
        _write(tmp_path, f"n{i}.md", "命中行")
    _write(tmp_path, "skip.log", "命中行")
    out = grep_files(str(tmp_path), {"pattern": "命中行", "glob": "*.md", "max_results": 3})
    assert out.count("命中行") == 3 and "已达上限" in out
    assert ".log" not in out


def test_grep_bad_regex(tmp_path):
    with pytest.raises(ToolError, match="正则不合法"):
        grep_files(str(tmp_path), {"pattern": "(unclosed"})

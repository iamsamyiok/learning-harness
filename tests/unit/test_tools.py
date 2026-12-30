# -*- coding: utf-8 -*-
"""工具层: 安全计算器、路径边界、覆盖保护、参数校验、执行器。"""
from __future__ import annotations

import os

import pytest

from learning_harness.tools.executor import ToolExecutor
from learning_harness.tools.registry import ToolRegistry
from learning_harness.tools.workspace import (ToolError, ToolUncertain, calculator, list_files,
                                              read_file, safe_eval, validate_args, write_file)


@pytest.mark.parametrize("expr,expected", [
    ("1+2*3", 7), ("(123*456)/789", 71.08745247148289), ("sqrt(2)", 1.4142135623730951),
    ("pi*2", 6.283185307179586), ("round(2.5678, 3)", 2.568), ("max(1,5,3)", 5),
    ("floor(-1.5)", -2), ("2**10", 1024), ("-abs(3)", -3),
])
def test_safe_eval_accepts(expr, expected):
    assert safe_eval(expr) == pytest.approx(expected)


@pytest.mark.parametrize("expr", [
    "__import__('os').system('dir')", "().__class__.__bases__", "open('x')", "[1,2,3]",
    "'abc'", "1 if 2 else 3", "lambda: 1", "2**99999", "sqrt.__call__(2)", "eval('1')",
    "1/0", "nan", "x = 5",
])
def test_safe_eval_rejects(expr):
    with pytest.raises((ValueError, SyntaxError, ZeroDivisionError)):
        safe_eval(expr)


def test_safe_eval_nested_pow_rejected_fast():
    """嵌套幂外层指数非字面量, 只查字面指数会挂死(9**9**9)。"""
    import time
    for expr in ["9**9**9", "(10**100)**100", "(10**1000)*(10**1000)*(10**1000)*(10**1000)*(10**1000)"]:
        t = time.time()
        with pytest.raises(ValueError):
            safe_eval(expr)
        assert time.time() - t < 1
    assert safe_eval("2**100") == 2**100          # 正常大整数仍可用


def test_calculator_tool_reports_error_not_crash():
    with pytest.raises(ToolError):
        calculator("ws", {"expression": "__import__('os')"})


def test_path_traversal_and_sibling_prefix_rejected(tmp_path):
    ws = tmp_path / "ws"
    (ws / "sub").mkdir(parents=True)
    with pytest.raises(ToolError):
        read_file(str(ws), {"path": "../secret.txt"})
    sibling = tmp_path / "ws_other"          # 字符串前缀相同, 但不是子目录
    sibling.mkdir()
    (sibling / "x.txt").write_text("x")
    with pytest.raises(ToolError):
        read_file(str(ws), {"path": str(sibling / "x.txt")})
    with pytest.raises(ToolError):
        write_file(str(ws), {"path": str(sibling / "y.txt"), "content": "y"})
    assert not (sibling / "y.txt").exists()


def test_symlink_escape_rejected(tmp_path):
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    (outside / "s.txt").write_text("secret")
    try:
        os.symlink(outside / "s.txt", ws / "link.txt")
    except (OSError, NotImplementedError) as e:  # Windows 无符号链接权限时跳过
        pytest.skip(f"cannot create symlink: {e}")
    with pytest.raises(ToolError):
        read_file(str(ws), {"path": "link.txt"})


def test_write_requires_explicit_overwrite_and_is_atomic(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    assert "wrote" in write_file(str(ws), {"path": "a/b.txt", "content": "v1"})
    assert (ws / "a" / "b.txt").read_text(encoding="utf-8") == "v1"
    with pytest.raises(ToolError, match="overwrite"):
        write_file(str(ws), {"path": "a/b.txt", "content": "v2"})
    assert (ws / "a" / "b.txt").read_text(encoding="utf-8") == "v1"   # 未被改动
    write_file(str(ws), {"path": "a/b.txt", "content": "v2", "overwrite": True})
    assert (ws / "a" / "b.txt").read_text(encoding="utf-8") == "v2"
    assert not list(ws.rglob("*.lh-tmp"))                                # 没有残留临时文件


def test_read_missing_file_and_listing(tmp_path):
    ws = tmp_path / "ws"
    (ws / "d").mkdir(parents=True)
    (ws / "d" / "f.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(ToolError):
        read_file(str(ws), {"path": "nope.txt"})
    assert "d/f.txt (5 B)" in list_files(str(ws), {})
    assert read_file(str(ws), {"path": "d/f.txt"}) == "hello"          # 返回纯内容, 不带文件名等装饰
    cut = read_file(str(ws), {"path": "d/f.txt", "limit": 3})
    assert cut.startswith("hel") and "已截断" in cut and "ollo" not in cut


def test_validate_args():
    spec = {"path": ("str", True), "limit": ("int", False), "overwrite": ("bool", False)}
    clean, errors, dropped = validate_args(spec, {"path": "a", "limit": 5, "extra": 1})
    assert clean == {"path": "a", "limit": 5} and not errors and dropped == ["extra"]
    clean, errors, _ = validate_args(spec, {"limit": 5})
    assert errors and clean == {"limit": 5}
    clean, errors, _ = validate_args(spec, {"path": "a", "limit": "5"})
    assert errors and "limit" in errors[0]
    clean, errors, _ = validate_args(spec, {"path": "a", "overwrite": "yes"})
    assert errors


def test_executor_validates_before_running_and_blocks_unknown_tool(tmp_path):
    ran = []

    def boom(root, args):
        ran.append(1)
        return "should not run"

    registry = ToolRegistry(str(tmp_path), extra_tools={
        "test.boom": {"fn": boom, "description": "d", "args": {"x": ("int", True)},
                      "risk": "low", "side_effects": False, "approval": "never", "idempotent": True}})
    executor = ToolExecutor(registry, timeout_s=5)
    with pytest.raises(ToolError, match="未注册"):
        executor.execute("shell", {"command": "dir"})
    with pytest.raises(ToolError, match="参数校验失败"):
        executor.execute("test.boom", {"x": "not-int"})
    assert ran == []                       # 参数不合法 → 工具函数根本没被调用
    out, meta = executor.execute("test.boom", {"x": 1, "junk": True})
    assert out == "should not run" and meta["dropped_args"] == ["junk"]
    assert ran == [1]


def test_executor_marks_side_effect_timeout_as_uncertain(tmp_path):
    import threading

    release, done = threading.Event(), threading.Event()

    def slow(root, args):
        release.wait(timeout=30)   # 确定性阻塞, 不靠 sleep 猜时序
        done.set()
        return "late"

    registry = ToolRegistry(str(tmp_path), extra_tools={
        "test.slow": {"fn": slow, "description": "d", "args": {}, "risk": "medium",
                      "side_effects": True, "approval": "never", "idempotent": False}})
    try:
        with pytest.raises(ToolUncertain):
            ToolExecutor(registry, timeout_s=1).execute("test.slow", {})
    finally:
        release.set()              # 放行弃权线程, 不留悬空线程污染后续用例
    assert done.wait(timeout=10)


def test_delegate_tool_without_freehand_is_clear_error(tmp_path):
    from learning_harness.tools.workspace import delegate_task
    with pytest.raises(ToolError, match="未配置"):
        delegate_task(str(tmp_path), {"prompt": "x"})


def test_validate_args_repairs_typo_key():
    """2026-12-29 实测弱模型写 "Bpath": 近似键改名采用, 不近似不猜。"""
    from learning_harness.tools.workspace import validate_args
    spec = {"path": ("str", True), "content": ("str", True)}
    clean, errors, dropped = validate_args(
        spec, {"Bpath": "a.txt", "content": "x"})
    assert clean == {"path": "a.txt", "content": "x"}
    assert errors == [] and dropped == []
    clean, errors, dropped = validate_args(
        spec, {"zzz": "a.txt", "content": "x"})
    assert "path" not in clean and errors

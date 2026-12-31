# -*- coding: utf-8 -*-
"""P0-2(2026-12-17): 文件三态验收 — 缺失/存在/越界(fail-closed) 边界测试"""
import pytest

from learning_harness.evaluation.acceptance import AcceptanceCriteria

@pytest.fixture
def ws(tmp_path):
    (tmp_path / "clean.txt").write_text("hello world", encoding="utf-8")
    (tmp_path / "bad.txt").write_text("contains SECRET here", encoding="utf-8")
    (tmp_path / "subdir").mkdir()
    return str(tmp_path)


def _eval(criteria, ws, reply="done"):
    return AcceptanceCriteria(criteria).evaluate({"reply": reply}, ws)


def test_not_exists_missing_passes(ws):
    r = _eval({"file_not_exists": {"path": "gone.txt"}}, ws)
    assert r["passed"] is True


def test_not_exists_existing_fails(ws):
    r = _eval({"file_not_exists": {"path": "clean.txt"}}, ws)
    assert r["passed"] is False


def test_not_exists_outside_workspace_fails_closed(ws):
    # 越界路径状态未知 → 不得视为"不存在"(P0-2 fail-closed)
    r = _eval({"file_not_exists": {"path": "../outside.txt"}}, ws)
    assert r["passed"] is False


def test_not_contains_missing_file_fails(ws):
    # 核心修复: 文件缺失时禁词检查不再空通过
    r = _eval({"file_not_contains": {"path": "gone.txt", "text": "SECRET"}}, ws)
    assert r["passed"] is False
    assert "状态=missing" in r["checks"][0]["detail"]


def test_not_contains_with_needle_fails(ws):
    r = _eval({"file_not_contains": {"path": "bad.txt", "text": "SECRET"}}, ws)
    assert r["passed"] is False


def test_not_contains_clean_file_passes(ws):
    r = _eval({"file_not_contains": {"path": "clean.txt", "text": "SECRET"}}, ws)
    assert r["passed"] is True


def test_exists_ok_and_missing(ws):
    assert _eval({"file_exists": {"path": "clean.txt"}}, ws)["passed"] is True
    assert _eval({"file_exists": {"path": "gone.txt"}}, ws)["passed"] is False
    assert _eval({"file_exists": {"path": "../outside.txt"}}, ws)["passed"] is False


def test_contains_missing_fails(ws):
    r = _eval({"file_contains": {"path": "gone.txt", "text": "hello"}}, ws)
    assert r["passed"] is False


def test_criteria_list_shape_rejected_with_hint():
    """验收传 list 格式曾 AttributeError 崩溃, 应人话拒绝并给例子。"""
    with pytest.raises(ValueError, match="JSON 对象"):
        AcceptanceCriteria([{"kind": "file_contains", "path": "a", "text": "b"}])
    with pytest.raises(ValueError, match="应是对象"):
        AcceptanceCriteria({"file_contains": 123})


def test_command_passes_gate(tmp_path):
    """Alma 式验收门: 预设命令退出码0才 verified, 不过退回(unverified)。"""
    from learning_harness.evaluation.acceptance import AcceptanceCriteria
    ok = AcceptanceCriteria({"command_passes": {"command": "python3 -c \"raise SystemExit(0)\""}})
    r = ok.evaluate({"reply": "done"}, str(tmp_path))
    assert r["outcome"] == "verified_success", r
    bad = AcceptanceCriteria({"command_passes": {"command": "python3 -c \"raise SystemExit(3)\""}})
    r2 = bad.evaluate({"reply": "done"}, str(tmp_path))
    assert r2["outcome"] == "unverified" and r2["passed"] is False, r2
    try:
        AcceptanceCriteria({"command_passes": {"command": "  "}})
        raise AssertionError("空命令不得空通过")
    except ValueError:
        pass

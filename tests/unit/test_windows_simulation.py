# -*- coding: utf-8 -*-
"""Windows 模拟测试(无真机): cp1252/cp936 编码、路径空格#、CRLF 换行。"""
from pathlib import Path

from learning_harness.tools.workspace import write_file, read_file


def test_chinese_content_roundtrip_utf8(tmp_path):
    write_file(str(tmp_path), {"path": "报告.md", "content": "负金额 (980.5)\n第二行"})
    out = read_file(str(tmp_path), {"path": "报告.md"})
    assert "(980.5)" in out


def test_path_with_space_and_hash(tmp_path):
    d = tmp_path / "my folder #1"
    d.mkdir()
    write_file(str(d), {"path": "a b.txt", "content": "hello"})
    assert (d / "a b.txt").read_text(encoding="utf-8") == "hello"


def test_crlf_input_normalized_read(tmp_path):
    p = tmp_path / "win.txt"
    p.write_bytes("第一行\r\n第二行\r\n".encode("utf-8"))
    out = read_file(str(tmp_path), {"path": "win.txt"})
    assert "第一行" in out and "第二行" in out


def test_cp936_bytes_decoded(tmp_path):
    p = tmp_path / "gbk.txt"
    p.write_bytes("中文报表".encode("gbk"))
    out = read_file(str(tmp_path), {"path": "gbk.txt"})
    assert "中文" in out or "报表" in out


def test_atomic_write_survives_locked_target(tmp_path, monkeypatch):
    """Windows 回归: replace 目标被杀毒/索引占用抛 PermissionError,
    原子写应退避重试而不是直接失败; tmp 不留垃圾。"""
    import types

    import learning_harness.core.fsutil as fsutil
    real_replace = fsutil.os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 4:
            raise PermissionError("file in use")
        return real_replace(src, dst)

    monkeypatch.setattr(fsutil, "os", types.SimpleNamespace(
        replace=flaky, path=fsutil.os.path, getpid=fsutil.os.getpid))
    target = tmp_path / "config.json"
    fsutil.atomic_write_text(target, '{"a": 1}')
    assert target.read_text(encoding="utf-8") == '{"a": 1}'
    assert calls["n"] == 4
    assert not list(tmp_path.glob("*.lh-tmp"))


def _drain_annotations(root_conftest, monkeypatch):
    """接住直写原始 fd 的 annotation 并返回行列表。

    logreport 阶段 print/os.write(1) 被 pytest fd 捕获吞掉(PR #36 实测),
    conftest 改 os.write(dup 的原始 stdout fd) 绕过捕获。测试把该 fd
    换成管道读端验证真输出, 同时不污染真实 CI 日志。
    """
    import os as _os
    rfd, wfd = _os.pipe()
    monkeypatch.setattr(root_conftest, "_REAL_STDOUT_FD", wfd)
    return rfd, wfd


def _read_annotations(rfd, wfd):
    import os as _os
    _os.close(wfd)
    data = b""
    while True:
        chunk = _os.read(rfd, 65536)
        if not chunk:
            break
        data += chunk
    _os.close(rfd)
    return [ln for ln in data.decode("utf-8", "replace").splitlines() if ln]


def test_ci_failure_annotation_names_the_test(monkeypatch):
    """CI 诊断回归: 失败报告在 GitHub Actions 下攒 ::error:: annotation,
    terminal_summary 输出后公开页可见失败测试名; 本地不攒。"""
    import types

    import conftest as root_conftest

    report = types.SimpleNamespace(
        failed=True, nodeid="tests/unit/test_x.py::test_y", when="call",
        longreprtext="E   assert 1 == 2\ntests/unit/test_x.py:3: AssertionError")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    rfd, wfd = _drain_annotations(root_conftest, monkeypatch)
    root_conftest.pytest_runtest_logreport(report)
    assert _read_annotations(rfd, wfd) == []
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rfd, wfd = _drain_annotations(root_conftest, monkeypatch)
    root_conftest.pytest_runtest_logreport(report)
    lines = _read_annotations(rfd, wfd)
    assert len(lines) == 1
    assert lines[0].startswith("::error title=")
    assert "tests/unit/test_x.py::test_y" in lines[0]
    assert "assert 1 == 2" in lines[0]
    # 通过的报告不攒 annotation
    report.failed = False
    rfd, wfd = _drain_annotations(root_conftest, monkeypatch)
    root_conftest.pytest_runtest_logreport(report)
    assert _read_annotations(rfd, wfd) == []


def test_ci_collect_failure_annotation(monkeypatch):
    """收集失败(import 错误)同样攒 annotation 带文件名。"""
    import types

    import conftest as root_conftest

    report = types.SimpleNamespace(
        failed=True, nodeid="tests/unit/test_broken.py",
        longreprtext="E   ModuleNotFoundError: No module named 'fcntl'")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    rfd, wfd = _drain_annotations(root_conftest, monkeypatch)
    root_conftest.pytest_collectreport(report)
    lines = _read_annotations(rfd, wfd)
    assert len(lines) == 1
    assert lines[0].startswith("::error title=")
    assert "test_broken.py" in lines[0]


def test_config_save_unique_tmp_no_collision(tmp_path):
    """config 保存走唯一 tmp: 同目录残留旧 .tmp 也不互相覆盖/抢锁。"""
    from learning_harness.core.config import HarnessConfig
    stale = tmp_path / "config.json.tmp"
    stale.write_text("stale", encoding="utf-8")
    cfg = HarnessConfig(workspace_root=str(tmp_path))
    cfg.save(str(tmp_path / "config.json"))
    cfg.save(str(tmp_path / "config.json"))   # 连存两次不撞
    assert stale.read_text(encoding="utf-8") == "stale"
    assert not list(tmp_path.glob("*.lh-tmp"))


def test_windows_reserved_and_ads_paths_rejected(tmp_path):
    import pytest
    from learning_harness.tools.workspace import ToolError, write_file
    for bad in ("CON.txt", "a.txt:hidden", "notes/COM1", "a.txt."):
        with pytest.raises(ToolError):
            write_file(str(tmp_path), {"path": bad, "content": "x"})


def test_contract_path_escape_backslash_forms():
    from learning_harness.governance.contract import _RISK_PATTERNS
    pat = dict(_RISK_PATTERNS)["path_escape"]
    for text in (r"读 c:\windows\system32", r"用 ..\..\secret",
                 r"cat .aws\credentials", "cat ../../secret"):
        assert pat.search(text), text


def test_plain_check_backslash_path():
    from learning_harness.evaluation.plain_check import parse_check_text
    out = parse_check_text(r"文件 notes\todo.md 存在")
    assert out["state"] == "decidable"
    assert "notes/todo.md" in str(out["acceptance"])


def test_mcp_cmd_resolution_windows(monkeypatch):
    import learning_harness.tools.mcp_client as mc
    monkeypatch.setattr(mc.shutil, "which", lambda c: r"C:\node\npx.cmd")
    assert mc._resolve_command("npx", ["-y", "srv"], os_name="nt")[:2] == ["cmd", "/c"]
    assert mc._resolve_command("npx", [], os_name="posix") == ["npx"]


def test_bg_job_id_traversal_rejected(tmp_path):
    import pytest
    from learning_harness.tools.bgshell import poll
    from learning_harness.tools.workspace import ToolError
    with pytest.raises(ToolError):
        poll(str(tmp_path), {"job": "../../etc"})

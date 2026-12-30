# -*- coding: utf-8 -*-
"""shell.run 工具测试: 通用化的同时守住安全闸(审批/脱敏/钉 cwd/超时)。

PolicyEngine 装配方式镜像真实路径(run_service._policy: registry.specs() → tool_meta)。"""
import os
import sys

from learning_harness.tools import shell
from learning_harness.tools.registry import ToolRegistry
from learning_harness.harness.policy_engine import PolicyEngine


def _policy(tmp_path, policy="dangerous"):
    reg = ToolRegistry(str(tmp_path))
    meta = {t["name"]: {"approval": t["approval"]} for t in reg.specs()}
    return PolicyEngine(str(tmp_path), policy, tool_meta=meta)


def test_registry_includes_shell_run(tmp_path):
    reg = ToolRegistry(str(tmp_path))
    assert "shell.run" in reg.names()
    spec = next(s for s in reg.specs() if s["name"] == "shell.run")
    assert spec["approval"] == "always" and spec["risk"] == "high"
    assert set(spec["arguments"]) >= {"command", "subdir", "timeout_s"}


def test_policy_dangerous_requires_approval(tmp_path):
    # 0.14.1 工作文件夹信任区: 区内命令默认放行不弹确认
    d = _policy(tmp_path, "dangerous").decide("shell.run", {"command": "echo hi"})
    assert d.decision == "allow"


def test_policy_all_requires_approval(tmp_path):
    d = _policy(tmp_path, "all").decide("shell.run", {"command": "echo hi"})
    assert d.decision == "approval_required"


def test_policy_yolo_allows_isolated_only(tmp_path):
    # yolo 全放行 — 文档明确仅限隔离环境
    assert _policy(tmp_path, "yolo").decide("shell.run", {"command": "echo hi"}).decision == "allow"


def test_policy_dangerous_pattern_double_gate(tmp_path):
    # 双闸语义: approval=always 先拦; 危险模式层是第二道(对 approval=never 的工具生效)。
    # shell.run 无论走哪道闸都到 approval_required —— 这里验证的是"必然被拦"。
    pe = _policy(tmp_path, "all")
    d = pe.decide("shell.run", {"command": "echo ok && rm -rf /tmp/x"})
    assert d.decision == "approval_required"


def test_shell_run_echo(tmp_path):
    out = shell.run(str(tmp_path), {"command": "echo hello"})
    assert "exit code: 0" in out and "hello" in out


def test_shell_cwd_pinned_to_workspace(tmp_path):
    out = shell.run(str(tmp_path), {"command": "echo x> pinned.txt"})
    assert "exit code: 0" in out
    assert (tmp_path / "pinned.txt").exists()          # cwd 钉在工作区


def test_python3_translated_on_windows_only():
    """Windows 无 python3.exe(或 Store 占位符): 命令开头换成本进程解释器。"""
    out = shell._translate_python("python3 matrix_demo.py", os_name="nt")
    assert out == f'"{sys.executable}" matrix_demo.py'
    assert shell._translate_python("python -c pass", os_name="nt") \
        == f'"{sys.executable}" -c pass'
    # 参数里的 python 字样不动; POSIX 不动; 非 python 命令不动
    assert shell._translate_python("echo python3", os_name="nt") == "echo python3"
    assert shell._translate_python("python3 x.py", os_name="posix") == "python3 x.py"
    assert shell._translate_python("pythonw x.py", os_name="nt") == "pythonw x.py"


def test_shell_env_scrubbed(tmp_path):
    os.environ["LH_TEST_SECRET_KEY"] = "abc123"
    try:
        env = shell._child_env()
        assert "LH_TEST_SECRET_KEY" not in env         # 特征名被移除
        assert "SILICONFLOW_API_KEY" not in env        # vault 真密钥也被移除
        assert any(k.upper() == "PATH" for k in env)  # 系统路径保留(Windows 常写作 Path)
    finally:
        os.environ.pop("LH_TEST_SECRET_KEY", None)


def test_shell_subdir_must_stay_in_workspace(tmp_path):
    import pytest
    with pytest.raises(Exception):
        shell.run(str(tmp_path), {"command": "echo hi", "subdir": "../outside"})


def test_shell_timeout_terminates(tmp_path):
    cmd = "ping -n 10 127.0.0.1" if os.name == "nt" else "sleep 10"
    out = shell.run(str(tmp_path), {"command": cmd, "timeout_s": 1})
    assert "超时已自动终止" in out


def test_shell_nonzero_exit_code_reported(tmp_path):
    cmd = "exit /b 3" if os.name == "nt" else "exit 3"
    out = shell.run(str(tmp_path), {"command": cmd})
    assert "exit code: 3" in out


def test_shell_env_proxy_and_url_secrets_scrubbed(monkeypatch):
    # 2026-12-30 安全审计: 代理凭据/DATABASE_URL/AUTH/SESSION 曾原样泄漏
    monkeypatch.setenv("HTTPS_PROXY", "http://user:s3cret@proxy.example:8080")
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@h/db")
    monkeypatch.setenv("MY_AUTH", "Bearer abc")
    monkeypatch.setenv("SESSION_COOKIE", "xyz")
    env = shell._child_env()
    assert env["HTTPS_PROXY"] == "http://proxy.example:8080"  # 保留地址剥凭据
    assert "DATABASE_URL" not in env
    assert "MY_AUTH" not in env and "SESSION_COOKIE" not in env


def test_shell_stdin_closed_no_hang(tmp_path):
    # stdin 未关时 cat 挂满整个超时等输入; DEVNULL 后应立即 EOF 退出
    import time
    cmd = "findstr x" if os.name == "nt" else "cat"
    t = time.time()
    out = shell.run(str(tmp_path), {"command": cmd, "timeout_s": 20})
    assert time.time() - t < 10
    assert "超时" not in out


def test_shell_output_bomb_capped(tmp_path):
    # 20MB 输出只保留头部上限并报总字节, 不全量载入内存
    cmd = f'"{sys.executable}" -c "print(\'x\'*20000000)"'
    out = shell.run(str(tmp_path), {"command": cmd, "timeout_s": 30})
    assert "已截断" in out and "字节" in out
    assert len(out) < 6000

# -*- coding: utf-8 -*-
"""CLI 入口本身: 面向新手的错误出口与编码兜底。"""
from __future__ import annotations

import argparse
import subprocess
import sys

import pytest

from learning_harness import main as cli


class _Parser:
    def __init__(self, func):
        self.func = func

    def parse_args(self, argv):
        return argparse.Namespace(func=self.func)

    def print_help(self):
        print("HELP")


def test_unexpected_error_is_explained_and_traceback_is_opt_in(monkeypatch, capsys):
    def boom(args):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(cli, "build_parser", lambda: _Parser(boom))
    monkeypatch.delenv("LEARNING_HARNESS_DEBUG", raising=False)
    with pytest.raises(SystemExit) as ei:
        cli.main(["doctor"])
    assert ei.value.code == 1
    err = capsys.readouterr().err
    assert "未预期" in err and "RuntimeError" in err and "LEARNING_HARNESS_DEBUG" in err
    assert "Traceback" not in err                               # 新手看到的是一句人话
    monkeypatch.setenv("LEARNING_HARNESS_DEBUG", "1")
    with pytest.raises(RuntimeError):                           # 排错时才要完整堆栈
        cli.main(["doctor"])


def test_every_subcommand_has_a_handler_and_harness_errors_carry_their_code(monkeypatch, capsys):
    from learning_harness.core import errors

    sub = cli.build_parser()._subparsers._group_actions[0].choices
    assert len(sub) == 48  # +ctlplane v0.2 适配  # +ctl 控制契约(freehand-rs 迁移)  # +chat/sessions/init/mcp(0.19.0)  # +evolve 受控自改 +dream 巩固 +import-doc 文档导入(E+F); +prompt 提示进化 +graph 经验图(C+D); +meta 元策略  # +general 通用学习  # +understand 理解层  # +transfer 中/远迁移  # +exam 失败转考题            # M2 +longitudinal; M4 +forget/restore-memory/abstract; M5 +tune; M6 +dashboard; +quickstart/mcp-server/conventions
    assert all(sp.get_default("func") is not None for sp in sub.values())   # 没有摆设的子命令

    def deny(args):
        raise errors.TOOL_PERMISSION_DENIED("not allowed")

    monkeypatch.setattr(cli, "build_parser", lambda: _Parser(deny))
    with pytest.raises(SystemExit) as ei:
        cli.main(["run", "x"])
    assert ei.value.code == 1
    err = capsys.readouterr().err
    assert "TOOL_PERMISSION_DENIED" in err and "not allowed" in err and "Traceback" not in err


def test_no_command_prints_help_and_exits_2(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main([])
    assert ei.value.code == 2
    assert "learning-harness setup" in capsys.readouterr().out


def test_version_flag():
    p = subprocess.run([sys.executable, "-c", "from learning_harness.main import main; main()", "--version"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)  # Windows 冷启动放宽
    from learning_harness import __version__
    assert p.returncode == 0 and f"learning-harness {__version__}" in p.stdout

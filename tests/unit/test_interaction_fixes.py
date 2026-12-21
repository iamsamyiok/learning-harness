# -*- coding: utf-8 -*-
"""0.15.2 真实交互复盘回归。

用户原话场景: 任务「找到矩阵运算的多种方法」+ 检查标准「实际例子编程
计算」, 程序却报"没法核实(没填检查标准)"、纯文字列举无代码无计算、
简单任务 45-57 秒、学到一条"不要只写文件(不靠谱,已丢掉)"。
"""
from pathlib import Path

import pytest

from conftest import ScriptedProvider, final, tool_call
from learning_harness.application.run_service import Harness
from learning_harness.evaluation.acceptance import AcceptanceCriteria
from learning_harness.evaluation.plain_check import parse_check_text, wants_code_example
from learning_harness.harness.orchestrator import EXECUTOR_SYSTEM_PROMPT
from learning_harness.learning.proposals import vague_problems
from learning_harness.learning.trajectory import should_reflect


@pytest.fixture(autouse=True)
def _logs_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("LEARNING_HARNESS_LOGS", str(tmp_path / "logs"))
    monkeypatch.setenv("LEARNING_HARNESS_HOME", str(tmp_path / "home"))


# ── 1. 检查标准: 填了却报没填 ──
def test_filled_programming_check_becomes_decidable():
    out = parse_check_text("实际例子编程计算", goal="找到矩阵运算的多种方法")
    assert out["state"] == "decidable"
    assert out["acceptance"] == {"code_example_ran": {}}
    assert out["undecidable"] == []


def test_check_states_distinguish_empty_and_undecidable():
    assert parse_check_text("")["state"] == "empty"
    assert parse_check_text(None)["state"] == "empty"
    out = parse_check_text("写得好一点，看起来专业")
    assert out["state"] == "undecidable"
    assert out["acceptance"] == {}
    assert "文件 demo.py 存在" in out["hint"]      # 给可判定的改写例子
    assert "不影响使用" in out["hint"]


def test_code_intent_from_goal_without_check_text():
    out = parse_check_text(None, goal="用编程实际例子计算矩阵乘法")
    assert out["acceptance"] == {"code_example_ran": {}}
    # 概念问答和写网页不逼写代码
    assert not wants_code_example("什么是编程")
    assert not wants_code_example("帮我写个简单的Html网页并打开给我看")
    assert parse_check_text(None, goal="帮我写个简单的Html网页")["state"] == "empty"


def test_code_example_ran_acceptance_needs_file_and_real_run(tmp_path):
    (tmp_path / "demo.py").write_text("print(42)", encoding="utf-8")
    crit = AcceptanceCriteria({"code_example_ran": {}})
    ok = crit.evaluate({"reply": "结果 42", "artifacts": ["demo.py"],
                        "tools_succeeded": ["workspace.write_file", "shell.run"]},
                       str(tmp_path))
    assert ok["passed"] is True
    # 只列概念: 无文件无运行 → 不通过
    concept_only = crit.evaluate({"reply": "矩阵乘法有很多方法…", "artifacts": [],
                                  "tools_succeeded": []}, str(tmp_path))
    assert concept_only["passed"] is False
    # 写了文件但没运行 → 不通过
    not_run = crit.evaluate({"reply": "写好了", "artifacts": ["demo.py"],
                             "tools_succeeded": ["workspace.write_file"]},
                            str(tmp_path))
    assert not_run["passed"] is False
    # 运行失败(tools_used 有 shell.run 但没成功)→ 不通过
    run_failed = crit.evaluate({"reply": "跑了", "artifacts": ["demo.py"],
                                "tools_used": ["shell.run"], "tools_succeeded": []},
                               str(tmp_path))
    assert run_failed["passed"] is False


# ── 2. 编程任务必须真写代码真运行 ──
def test_executor_prompt_requires_real_code_and_fast_path():
    assert "Programming / calculation / example / demo" in EXECUTOR_SYSTEM_PROMPT
    assert "never answered with a concept list only" in EXECUTOR_SYSTEM_PROMPT
    assert "actual output" in EXECUTOR_SYSTEM_PROMPT
    assert "fast path" in EXECUTOR_SYSTEM_PROMPT


def _make_harness(cfg, queue):
    calls = []

    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses = queue
        prov.calls = calls
        return prov

    return Harness(cfg, provider_factory=factory, data_dir=cfg.data_dir), calls


async def test_matrix_programming_task_writes_and_runs_code(cfg):
    """原场景端到端: 检查标准自动判定, 代码文件落盘且真实运行, 验收通过。"""
    code = ("a=[[1,2],[3,4]]; b=[[5,6],[7,8]]\n"
            "c=[[sum(a[i][k]*b[k][j] for k in range(2)) for j in range(2)]"
            " for i in range(2)]\nprint(c)\n")
    queue = [tool_call("workspace.write_file", path="matrix_demo.py", content=code),
             tool_call("shell.run", command="python3 matrix_demo.py"),
             final("矩阵乘法实际计算结果: [[19, 22], [43, 50]]")]
    h, _ = _make_harness(cfg, queue)
    sess = h.sessions.create()
    out = await h.chat_turn(sess["id"], "找到矩阵运算的多种方法",
                            check_text="实际例子编程计算", learn=False)
    assert out["check_state"] == "decidable"
    assert out["passed"] is True
    assert Path(cfg.resolved_workspace(), "matrix_demo.py").exists()
    assert "shell.run" in out["tools_succeeded"]
    assert out["timing_ms"]["total_ms"] >= out["timing_ms"]["execution_ms"] >= 0


async def test_concept_only_reply_fails_programming_check(cfg):
    queue = [final("矩阵运算方法: 定义法、分块法、消元法、分解法…")]
    h, _ = _make_harness(cfg, queue)
    sess = h.sessions.create()
    out = await h.chat_turn(sess["id"], "找到矩阵运算的多种方法",
                            check_text="实际例子编程计算", learn=False)
    assert out["passed"] is False      # 只列概念不再蒙混过关


# ── 3. 简单任务慢: 未验证不反思, 省一次模型调用 ──
def test_unverified_run_skips_reflection_but_failure_reflects():
    ok = {"status": "done", "tool_calls": 1, "model_calls": 2}
    assert should_reflect(ok, {"passed": None, "outcome": "unverified"}, True, 3) \
        == (False, "unverified_no_reflection")
    assert should_reflect(ok, {"passed": False}, True, 3) \
        == (True, "acceptance_not_passed")


async def test_simple_unverified_task_makes_no_reflection_call(cfg):
    """写个简单网页: 写文件 + final 两次模型调用到此为止, 不再反思。"""
    queue = [tool_call("workspace.write_file", path="simple.html",
                       content="<h1>hi</h1>"),
             final("已创建 simple.html, 点预览链接打开")]
    h, calls = _make_harness(cfg, queue)
    sess = h.sessions.create()
    out = await h.chat_turn(sess["id"], "帮我写个简单的Html网页并打开给我看")
    assert out["passed"] is None
    assert out["check_state"] == "empty"
    assert len(calls) == 2                       # 没有第三次反思调用
    assert out["reflection"]["triggered"] is False
    assert out["timing_ms"]["reflection_ms"] < 30000  # Win3.11 冷机放宽; 关键是无反思调用


# ── 4/5. 文案与学到条目展示 ──
def test_ui_wording_plain_and_discarded_candidates_hidden():
    html = (Path(__file__).resolve().parents[2] / "src" / "learning_harness"
            / "ui" / "static" / "index.html").read_text(encoding="utf-8")
    assert "已完成，未自动验证" in html
    assert "没法核实（没填检查标准）" not in html
    assert "就不算数了" not in html
    # 聊天里只展示真正学到的状态, rejected/validation_failed 被过滤
    assert "['monitored','active','pending_review','merged_support']" in html


def test_vague_proposal_quality_gate():
    assert vague_problems({"title": "创建并打开 HTML 网页时不要只写文件",
                           "content": "创建并打开 HTML 网页时不要只写文件"})
    assert vague_problems({"title": "认真", "content": "下次认真一点"})
    # 带具体替代做法的否定可执行, 放行
    assert vague_problems({"title": "打开网页",
                           "content": "不要只写文件, 要给预览链接让用户点开"}) == []
    assert vague_problems({"title": "先看目录",
                           "content": "写之前先 list_files"}) == []

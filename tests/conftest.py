# -*- coding: utf-8 -*-
"""测试公共夹具。ScriptedProvider 按顺序返回预设的模型输出, 并记录每次收到的 messages ——
测试据此断言"模型到底看到了什么", 而不是只看最终字符串。"""
from __future__ import annotations

import copy
import json
import os
import time

import pytest

from learning_harness.core import errors
from learning_harness.core.config import HarnessConfig, ProviderConfig
from learning_harness.harness.orchestrator import Orchestrator
from learning_harness.harness.policy_engine import PolicyEngine
from learning_harness.tools.registry import ToolRegistry


class ScriptedProvider:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls: list[list[dict]] = []

    async def chat(self, messages, overrides=None):
        self.calls.append(copy.deepcopy(messages))
        if not self.responses:
            raise errors.MODEL_BAD_RESPONSE("scripted responses exhausted")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        content = item(messages) if callable(item) else item
        return {"content": content, "model": "scripted", "latency_ms": 1,
                "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                          "total_tokens": 120, "cached_tokens": 0}}

    def text(self, index: int) -> str:
        return "\n".join(str(m.get("content", "")) for m in self.calls[index])


def tool_call(name, **arguments):
    return json.dumps({"type": "tool_call", "name": name, "arguments": arguments})


def final(text):
    return json.dumps({"type": "final", "content": text})


def ask(text):
    return json.dumps({"type": "ask_user", "content": text})


def first_ref(text: str) -> str:
    """轨迹文本里第一个 step_N 编号。"""
    import re
    m = re.search(r"\[(step_\d+)\]", text)
    return m.group(1) if m else "run"


def reflection_json(ref: str, title="部署前先核对路径", content="写入文件前先用 list_files 确认目录结构",
                    evidence_level="E1", **extra):
    return json.dumps({
        "summary": "s", "learning_value": "low",
        "observations": [{"claim": "tool ran", "claim_type": "observed", "evidence_refs": [ref]}],
        "hypotheses": [],
        "proposals": [{"type": "rule", "title": title, "content": content,
                       "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]},
                       "evidence_refs": [ref], "counterexamples": [],
                       "evidence_level": evidence_level, **extra}]}, ensure_ascii=False)


def wait_until(predicate, timeout_s=60.0, interval_s=0.05, description="条件"):
    """确定性等待: 轮询 predicate 直到真值或超时(单调时钟截止)。

    Windows CI 慢(冷启动/杀毒扫描)时固定 sleep 次数/秒数必偶发失败;
    等"状态达成"而不是等"时间流逝"。predicate 抛 OSError 视为未达成
    (文件锁/连接未就绪), 其他异常照常抛。超时抛 AssertionError 带描述。
    """
    deadline = time.monotonic() + timeout_s
    last = None
    while True:
        try:
            last = predicate()
        except OSError:
            last = None
        if last:
            return last
        if time.monotonic() >= deadline:
            raise AssertionError(
                f"等待超时({timeout_s}s): {description}; 最后结果: {last!r}")
        time.sleep(interval_s)


def join_threads(threads, timeout_s=60.0, description="工作线程"):
    """带截止的 join: 线程卡死时明确失败, 不让套件无限挂起。"""
    deadline = time.monotonic() + timeout_s
    for t in threads:
        t.join(timeout=max(0.0, deadline - time.monotonic()))
    alive = [t.name for t in threads if t.is_alive()]
    assert not alive, f"{description} 超时未结束: {alive}"


@pytest.fixture
def cfg(tmp_path):
    os.makedirs(tmp_path / "ws", exist_ok=True)
    return HarnessConfig(
        workspace_root=str(tmp_path / "ws"), data_dir=str(tmp_path / "data"),
        max_turns=30, max_tool_calls=40, run_timeout_s=30, retry_backoff_s=0,
        context_limit_tokens=32_000,
        providers=[ProviderConfig(id="t", role="executor", base_url="https://mock.test/v1",
                                  model_name="m", api_key="test-key")])


def make_orch(cfg, responses, extra_tools=None, confirm_fn=None):
    """装配一个带脚本化模型的 orchestrator。返回 (orch, events_log, ws)。"""
    ws = cfg.resolved_workspace()
    os.makedirs(ws, exist_ok=True)
    registry = ToolRegistry(ws, extra_tools=extra_tools)
    meta = {t["name"]: {"approval": t["approval"]} for t in registry.specs()}
    policy = PolicyEngine(ws, cfg.approval_policy, tool_meta=meta)
    log: list[tuple[str, dict]] = []
    orch = Orchestrator(cfg, ScriptedProvider(responses), registry, policy,
                        on_event=lambda t, p: log.append((t, p)), confirm_fn=confirm_fn)
    return orch, log, ws


def types(log):
    return [t for t, _ in log]


def _gh_escape_data(text: str) -> str:
    """GitHub Actions workflow command 数据段转义(% 必须先转)。"""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _gh_escape_property(text: str) -> str:
    """GitHub Actions workflow command 属性段转义(在数据段基础上加 : 与 ,)。"""
    return _gh_escape_data(text).replace(":", "%3A").replace(",", "%2C")


# CI 失败 annotation 兜底队列: 直写原始 fd 失败时攒到
# terminal_summary 阶段经 terminalreporter 输出。
_ci_annotations: list[str] = []
# conftest 导入时 pytest fd 捕获尚未启动, 先 dup 一份原始 stdout fd。
# logreport 阶段 print/sys.__stdout__/os.write(1) 全被捕获吞掉
# (2026-12-21 PR #36 annotation 没出现在公开页), 写 dup 的原始 fd
# 才能绕过捕获直达 CI 日志行首, GitHub 才识别 workflow command。
try:
    _REAL_STDOUT_FD = os.dup(1)
except OSError:
    _REAL_STDOUT_FD = None


def _emit_ci_annotation(line: str) -> None:
    if _REAL_STDOUT_FD is not None:
        try:
            os.write(_REAL_STDOUT_FD, (line + "\n").encode("utf-8", "replace"))
            return
        except OSError:
            pass
    _ci_annotations.append(line)  # 直写失败兜底: terminal_summary 再输出


def pytest_runtest_logreport(report):
    """CI 失败诊断: 把失败测试名攒成 GitHub annotation(::error::)。

    背景: PR #36 Windows 3.11 持续失败, 但连接器/公开页只看得到
    "pytest · windows-latest · Python 3.11 exit code 1", 拿不到失败
    测试名, 只能盲修。annotation 会出现在 Actions run 公开页的
    Annotations 区, 无需登录看日志即可定位到具体测试。
    只在 GitHub Actions 环境输出, 本地跑套件不受污染。
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    if not report.failed:
        return
    # report.longreprtext 首行通常是异常类型+消息; 截断防 annotation 过长
    detail = ""
    longrepr = getattr(report, "longreprtext", "") or ""
    for line in longrepr.splitlines():
        line = line.strip()
        if line.startswith("E ") or line.startswith("E\t"):
            detail = line[1:].strip()
            break
    if not detail and longrepr.strip():
        detail = longrepr.strip().splitlines()[-1].strip()
    message = f"{report.nodeid} [{report.when}]"
    if detail:
        message += f": {detail[:300]}"
    _emit_ci_annotation(
        f"::error title={_gh_escape_property('pytest failed: ' + report.nodeid)}"
        f"::{_gh_escape_data(message)}")


def pytest_collectreport(report):
    """收集阶段失败(import 错误等)同样攒 annotation, 否则整文件挂掉也看不见名。"""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    if not report.failed:
        return
    longrepr = getattr(report, "longreprtext", "") or ""
    detail = longrepr.strip().splitlines()[-1].strip()[:300] if longrepr.strip() else ""
    message = f"collect {report.nodeid}"
    if detail:
        message += f": {detail}"
    _emit_ci_annotation(
        f"::error title={_gh_escape_property('pytest collect failed: ' + report.nodeid)}"
        f"::{_gh_escape_data(message)}")


def pytest_terminal_summary(terminalreporter):
    """把攒下的 CI annotation 输出到真实日志(捕获已关闭的阶段)。"""
    for line in _ci_annotations:
        terminalreporter.write_line(line)
    _ci_annotations.clear()


@pytest.fixture(autouse=True)
def _no_proxy_env(monkeypatch):
    """测试零网络: 清除宿主代理变量, 避免 httpx 解析代理/NO_PROXY 干扰 mock。

    同时禁用启动自动检查更新线程(0.15.1): create_app 默认会起线程真连 PyPI,
    违反套件零网络纪律; Windows 上线程迟到写日志还会撞 tmp 清理文件锁。
    需要测更新检查的用例自行 mock fetcher, 不靠真网络。
    """
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                 "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LEARNING_HARNESS_NO_UPDATE_CHECK", "1")
    # 同理禁用定时任务后台线程: 它 60 秒醒一次, Windows 慢套件里会醒来
    # 读写已清理的 tmp 数据目录, 与全局 monkeypatch(os.replace 等)互相干扰
    monkeypatch.setenv("LEARNING_HARNESS_NO_SCHEDULER", "1")


@pytest.fixture(autouse=True)
def _close_test_clients(monkeypatch):
    """自动关闭本用例创建的全部 TestClient。

    Windows 上未关闭的 TestClient 持有 DB/日志文件句柄, tmp_path
    清理时 sharing violation 偶发 teardown 失败(慢机 3.11 最易撞)。
    逐个用例手动 close 易漏, 这里统一登记统一关。
    """
    clients = []
    try:
        from fastapi.testclient import TestClient
    except Exception:
        yield
        return
    orig_init = TestClient.__init__

    def tracking_init(self, *a, **k):
        orig_init(self, *a, **k)
        clients.append(self)

    monkeypatch.setattr(TestClient, "__init__", tracking_init)
    yield
    for c in clients:
        try:
            c.close()
        except Exception:
            pass

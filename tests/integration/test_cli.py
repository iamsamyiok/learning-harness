# -*- coding: utf-8 -*-
"""真实命令行端到端: 起一个本地的 OpenAI 兼容模拟服务, 用真正的 learning-harness 命令走完
小白第一次上手的完整流程: setup → doctor → run → proposals(合同自动决定) → memory(试用) → 再 run(注入)。
不使用脚本化对象 —— 配置文件、keys.env、SQLite、HTTP 请求全是真实发生的。"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import wait_until


class _MockModel(BaseHTTPRequestHandler):
    """按调用顺序返回预设内容; 反思请求(轨迹里带 [step_N])按轨迹生成一条带真实证据的候选。"""

    def log_message(self, *a):  # 安静
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            return self._send(200, {"object": "list", "data": [{"id": "mock-model", "object": "model"}]})
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        if self.headers.get("Authorization") != "Bearer unit-test-key":
            return self._send(401, {"error": {"message": "bad key"}})
        req = json.loads(raw or b"{}")
        self.server.requests.append(req)
        if req.get("max_tokens", 999) <= 16:          # doctor 的极小对话探测: 不消耗剧本
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": "pong"}}]})
        last = str(req["messages"][-1].get("content", "")) if req.get("messages") else ""
        if last.startswith("TRAJECTORY:"):            # 反思请求(注意: 工具结果里也有 [step_N], 不能用它判断)
            if not self.server.reflection_title:
                return self._send(500, {"error": {"message": "unexpected second reflection call"}})
            ref = re.search(r"\[(step_\d+)\]", last).group(1)
            content = json.dumps({
                "summary": "s", "learning_value": "low",
                "observations": [{"claim": "tool ran", "claim_type": "observed", "evidence_refs": [ref]}],
                "hypotheses": [],
                "proposals": [{"type": "rule", "title": self.server.reflection_title,
                               "content": "写入文件前先用 workspace.list_files 确认目录结构",
                               "scope": {"task_types": ["file_task"], "tools": ["workspace.write_file"]},
                               "evidence_refs": [ref], "counterexamples": [], "evidence_level": "E1"}]},
                ensure_ascii=False)
            self.server.reflection_title = ""          # 只反射一次
        else:
            if not self.server.script:                # 剧本用完 = 程序发出了预期外的请求, 不许碰巧通过
                return self._send(500, {"error": {"message": "mock script exhausted"}})
            item = self.server.script.pop(0)
            if isinstance(item, tuple):               # ("http 错误", 状态码, 响应体): 模拟真实渠道的错误
                return self._send(item[0], item[1])
            content = item
        self._send(200, {"id": "mock", "object": "chat.completion", "model": "mock-model",
                         "choices": [{"index": 0, "finish_reason": "stop",
                                      "message": {"role": "assistant", "content": content}}],
                         "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}})


@pytest.fixture
def mock_model():
    # 直接绑 0 让系统分配端口: 先探后绑有竞态(探到的端口可能被抢)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockModel)
    srv.daemon_threads = True
    srv.requests, srv.script, srv.reflection_title = [], [], ""
    th = threading.Thread(target=lambda: srv.serve_forever(poll_interval=0.05),
                          daemon=True)
    th.start()
    try:
        yield srv
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=10)


def tool_call(name, **arguments):
    return json.dumps({"type": "tool_call", "name": name, "arguments": arguments})


FINAL = json.dumps({"type": "final", "content": "created notes/todo.md"})


@pytest.fixture
def lh(tmp_path, mock_model):
    home, ws = tmp_path / "home", tmp_path / "ws"
    default = Path(sys.executable).parent / ("learning-harness.exe" if os.name == "nt" else "learning-harness")
    # LEARNING_HARNESS_EXE: 指定要测的可执行文件(用于验证 PyInstaller 打包产物), 默认测环境里安装的那个
    exe = Path(os.environ["LEARNING_HARNESS_EXE"]) if os.environ.get("LEARNING_HARNESS_EXE") else default
    cmd = [str(exe)] if exe.is_file() else [sys.executable, "-c", "from learning_harness.main import main; main()"]
    env = {**os.environ, "LEARNING_HARNESS_HOME": str(home), "PYTHONIOENCODING": "utf-8"}
    env.pop("LH_MOCK_KEY", None)

    def run(*args, stdin: str | None = None, check=True, env_override: dict | None = None):
        p = subprocess.run(cmd + list(args), input=stdin, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", env=env_override or env,
                           timeout=180, cwd=str(tmp_path))  # Windows 冷启动+杀毒扫描放宽
        if check and p.returncode != 0:
            raise AssertionError(f"`learning-harness {' '.join(args)}` 退出码 {p.returncode}\n"
                                 f"stdout:\n{p.stdout}\nstderr:\n{p.stderr}")
        return p

    run.env, run.cmd = env, cmd
    return run, home, ws, mock_model


def _kill_tree(p) -> None:
    """结束 serve 进程及其子进程(单文件 exe 是"引导进程 + 真正进程"两层, 只杀父进程会留下孤儿)。"""
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        p.terminate()
    try:
        p.wait(timeout=30)
    except subprocess.TimeoutExpired:
        p.kill()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass


def test_cli_serve_starts_a_real_server(lh):
    """真实启动 serve 进程。打包成 exe 后, 动态导入的依赖(uvicorn / anyio)和网页资源最容易在这里缺失。"""
    import urllib.request
    run, home, ws, srv = lh
    run("setup", "--preset", "custom", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}/v1",
        "--model", "mock-model", "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws),
        stdin="unit-test-key\n")
    # 端口先探后绑有竞态 + serve 自己会顺延找空闲端口: 换端口重试整轮,
    # stderr 落文件(管道在 Windows 上写满会阻塞子进程, 且读不到诊断)
    last_err = ""
    for attempt in range(3):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        err_path = home / f"serve-{attempt}.log"
        with open(err_path, "wb") as err_f:
            p = subprocess.Popen(
                run.cmd + ["serve", "--port", str(port), "--no-open"],
                env=run.env, cwd=str(home),
                stdout=subprocess.DEVNULL, stderr=err_f)
            try:
                base = f"http://127.0.0.1:{port}"

                def fetch(path):
                    if p.poll() is not None:
                        raise RuntimeError(f"serve 提前退出({p.returncode})")
                    return urllib.request.urlopen(base + path, timeout=5)

                # 单文件 exe 先解压再启动 + Windows 杀毒扫描: 等状态达成
                page = wait_until(
                    lambda: fetch("/").read().decode("utf-8"),
                    timeout_s=90, interval_s=0.5,
                    description="serve 首页可访问")
                assert "<html" in page.lower() and "learning-" in page
                assert wait_until(lambda: fetch("/api/docs").status == 200,
                                  timeout_s=30, description="/api/docs 200")
                settings = json.loads(wait_until(
                    lambda: fetch("/api/settings").read().decode("utf-8"),
                    timeout_s=30, description="/api/settings 可访问"))
                assert settings["approval_policy"] == "dangerous"
                assert "unit-test-key" not in json.dumps(settings)
                return
            except (AssertionError, RuntimeError) as e:
                last_err = f"{e}; stderr: {err_path.read_bytes()[-600:]!r}"
            finally:
                _kill_tree(p)
    raise AssertionError(f"serve 三轮启动均失败: {last_err}")


def test_cli_survives_a_non_utf8_console(lh):
    """真实事故(CI 抓到): Windows 上输出进管道时默认 cp1252/cp936, 打印 ✓ 和中文直接崩溃。
    这里去掉测试环境里的 UTF-8 变量, 模拟新手把输出重定向到文件、或英文版系统的情况。"""
    run, home, ws, srv = lh
    plain = {k: v for k, v in run.env.items() if k != "PYTHONIOENCODING"}
    plain["PYTHONUTF8"] = "0"
    run("setup", "--preset", "custom", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}/v1",
        "--model", "mock-model", "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws),
        stdin="unit-test-key\n", env_override=plain)
    p = run("doctor", env_override=plain)
    assert "一切正常" in p.stdout and "✓" in p.stdout and "Traceback" not in p.stderr
    srv.script += [FINAL]
    p = run("run", "hello", "--no-learn", check=False, env_override=plain)
    assert p.returncode == 0 and "unverified" in p.stdout       # 能正常跑完并如实标注"未核实"


def test_first_time_user_flow(lh):
    run, home, ws, srv = lh
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"

    # 1) 配置: 密钥从标准输入进入, 只落在本机 keys.env
    p = run("setup", "--preset", "custom", "--base-url", url, "--model", "mock-model",
            "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws), stdin="unit-test-key\n")
    assert "unit-test-key" not in p.stdout + p.stderr                     # 屏幕上绝不回显密钥
    assert "unit-test-key" not in (home / "config.json").read_text(encoding="utf-8")
    assert "LH_MOCK_KEY=unit-test-key" in (home / "keys.env").read_text(encoding="utf-8")
    assert "一切正常" in p.stdout                                        # setup 末尾自动做了体检

    # 2) 体检
    assert "一切正常" in run("doctor").stdout

    # 3) 第一次任务: 模型写文件 → 读回 → 结束; 之后反思产生一条学习候选
    srv.script += [tool_call("workspace.write_file", path="notes/todo.md", content="- [ ] demo"),
                   tool_call("workspace.read_file", path="notes/todo.md"), FINAL]
    srv.reflection_title = "写文件前先确认目录"
    p = run("run", "在工作区创建 notes/todo.md, 写入一条待办, 再读出来确认",
            "--acceptance", json.dumps({"file_exists": {"path": "notes/todo.md"},
                                        "file_contains": {"path": "notes/todo.md", "text": "demo"}}),
            "--task-type", "file_task")
    out_text = p.stdout
    assert (ws / "notes" / "todo.md").read_text(encoding="utf-8") == "- [ ] demo"
    assert "verified_success" in out_text and "注入记忆 0 条" in out_text
    assert "1 条经验已按学习合同进入试用期" in out_text and "写文件前先确认目录" in out_text
    assert "learning-harness proposals" in out_text                     # 告诉新手去哪看自动决定
    assert srv.requests[0]["model"] == "mock-model" and "tools" not in srv.requests[0]   # 纯文本协议, 不用原生 tool_calls
    assert (ws / ".lh-write-probe").exists() is False                   # 体检探针已清理
    rid1 = re.search(r"(run_[0-9a-f]+)", out_text).group(1)
    shown = run("show", rid1).stdout
    assert "action.rejected" not in shown                                # 严格按剧本走完, 没有靠"纠正"蒙混
    assert shown.count("tool.execution_succeeded") == 2

    # 4) 无需审批: 合同已自动发布为试用记忆, proposals 展示决定与原因码
    listing = run("proposals").stdout
    assert "[approved]" in listing and "写文件前先确认目录" in listing and "证据 E1" in listing
    assert "CONTRACT_OK" in listing
    mem = run("memory").stdout
    assert "写文件前先确认目录" in mem and "[monitored]" in mem and "证据 E1" in mem

    # 5) 人工 approve 仍可用但只是幂等干预, 不重复发布
    pid = re.search(r"^\s*(\S+)\s+\[approved\]", listing, re.M).group(1)
    assert "幂等" in run("approve", pid, "--note", "看起来靠谱").stdout

    # 6) 第二次同类任务: 经验被注入, 模型真的在请求里看到了它
    srv.script += [FINAL]
    p = run("run", "再创建一个 notes/other.md", "--task-type", "file_task", "--no-learn", "--json")
    out = json.loads(p.stdout)
    assert out["status"] == "done" and out["memory_injected"] and out["memory_skipped"] == {}
    assert "<untrusted_memory>" in json.dumps(srv.requests[-1], ensure_ascii=False)
    assert "unit-test-key" not in p.stdout                                        # JSON 输出里也没有密钥

    # 7) 范围不符的任务: 说明为什么没注入, 而不是沉默
    srv.script += [FINAL]
    p = run("run", "分析这份数据", "--task-type", "data_analysis", "--no-learn")
    assert "注入记忆 0 条" in p.stdout and "适用范围不符" in p.stdout and "--task-type" in p.stdout

    # 8) 记录 / 导出 / 备份 都能用, 且导出物里没有密钥
    rid = out["run_id"]
    assert "evaluation.completed" in run("show", rid).stdout
    run("export")
    run("backup")
    leaks = [str(f) for f in home.rglob("*") if f.is_file()
             and f.name != "keys.env" and "unit-test-key" in f.read_bytes().decode("utf-8", "replace")]
    assert leaks == []


def test_cli_reports_model_errors_without_leaking_key_and_exits_nonzero(lh):
    run, home, ws, srv = lh
    run("setup", "--preset", "custom", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}/v1",
        "--model", "mock-model", "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws),
        stdin="unit-test-key\n")
    srv.script += [FINAL]
    p = run("run", "hello", "--no-learn", "--json", check=False)
    assert p.returncode == 0
    # W2 + 2026-12-20: 模型连续三次输出非法内容(两次纠正后) → 优雅降级为纯文本回复
    srv.script += ["garbage", "more garbage", "still garbage"]
    p = run("run", "hello again", "--no-learn", check=False)
    assert p.returncode == 0 and "still garbage" in p.stdout   # 降级但给出回复
    assert "unit-test-key" not in p.stdout + p.stderr


def test_cli_quota_exhausted_tells_a_beginner_what_to_do(lh):
    run, home, ws, srv = lh
    run("setup", "--preset", "custom", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}/v1",
        "--model", "mock-model", "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws),
        stdin="unit-test-key\n")
    srv.script += [(429, {"error": {"message": "insufficient balance"}})]   # 真实渠道额度用完时的响应
    p = run("run", "hello", check=False)
    assert p.returncode != 0 and "MODEL_QUOTA_EXHAUSTED" in p.stdout
    # 0.14.0 人话报错: 英文技术细节只进日志, 界面只给中文下一步
    assert "insufficient balance" not in p.stdout
    assert "额度用完了" in p.stdout and "重试也没用" in p.stdout and "换一个免费渠道" in p.stdout
    assert "模型这次没有回答" in p.stdout and "no_model_response" not in p.stdout
    task_calls = [r for r in srv.requests if r.get("max_tokens", 999) > 16]   # 不算 setup/doctor 的探测
    assert len(task_calls) == 1                  # 不重试、不反思: 不白白消耗时间


def test_missing_key_is_explained_not_crashed(lh):
    run, home, ws, srv = lh
    run("setup", "--preset", "custom", "--base-url", f"http://127.0.0.1:{srv.server_address[1]}/v1",
        "--model", "mock-model", "--env-name", "LH_GONE_KEY", "--key-stdin", "--workspace", str(ws),
        stdin="unit-test-key\n")
    os.remove(home / "keys.env")           # 密钥文件丢了
    p = run("run", "hello", "--no-learn", check=False)
    assert p.returncode != 0 and "LH_GONE_KEY" in p.stderr + p.stdout
    assert "learning-harness setup" in p.stderr + p.stdout          # 给出的下一步必须是真实存在的命令
    assert "--setup" not in p.stderr + p.stdout                     # 而不是曾经写错的 "--setup"
    assert "Traceback" not in p.stderr

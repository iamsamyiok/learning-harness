# -*- coding: utf-8 -*-
"""本地 Web/HTTP 接口的安全边界, 以及 CLI 的 提问恢复 / 配对基准实验。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from conftest import ScriptedProvider, final
from learning_harness.api.app import create_app
from test_cli import FINAL, lh, mock_model, tool_call  # 同目录: pytest 会把本目录加入 sys.path; 夹具一并导入


def _factory(queue: list, calls: list):
    def factory(provider_cfg):
        prov = ScriptedProvider()
        prov.responses, prov.calls = queue, calls
        return prov
    return factory


def test_api_serves_ui_and_runs_with_guardrails(cfg):
    calls: list = []
    app = create_app(cfg, provider_factory=_factory([final("hello from api")], calls),
                     data_dir=cfg.data_dir)
    with TestClient(app) as c:
        page = c.get("/")
        assert page.status_code == 200 and "<html" in page.text.lower()
        assert "test-key" not in page.text and "test-key" not in json.dumps(c.get("/api/settings").json())
        names = [t["name"] for t in c.get("/api/tools").json()]
        assert "workspace.write_file" in names and "shell" not in names      # 没有任意命令执行工具
        assert c.get("/api/settings", headers={"Host": "evil.example"}).status_code == 400
        evil = c.post("/api/runs", json={"goal": "hi"}, headers={"Origin": "https://evil.example"})
        assert evil.status_code == 403 and not calls                        # 跨站写请求: 任务根本没开始
        plain = c.post("/api/runs", content=b"goal=hi", headers={"Content-Type": "text/plain"})
        assert plain.status_code == 415                                    # 表单 пост(跨站可伪造)被拒绝

        r = c.post("/api/runs", json={"goal": "say hello", "learn": False})
        assert r.status_code == 200
        body = r.json()
        rid = body["run_id"]
        assert body["status"] == "done" and body["reply"] == "hello from api"
        # 两套状态词汇: POST 返回的是"执行结果状态"(done/...), 运行记录里的是 Run 状态机的终态(succeeded/...)
        assert c.get(f"/api/runs/{rid}").json()["status"] == "succeeded"
        assert any(e["event_type"] == "evaluation.completed"
                   for e in c.get(f"/api/runs/{rid}/events").json())
        assert c.get("/api/runs/does-not-exist").status_code == 404
        assert c.get("/api/metrics").json()["total"] == 1
        assert c.post(f"/api/runs/{rid}/feedback", json={"verdict": "ok"}).json()["recorded"] == "ok"


def _setup(lh, tmp_path) -> str:
    run, home, ws, srv = lh
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    run("setup", "--preset", "custom", "--base-url", url, "--model", "mock-model",
        "--env-name", "LH_MOCK_KEY", "--key-stdin", "--workspace", str(ws), stdin="unit-test-key\n")
    return url


def test_cli_ask_user_pauses_then_resume_finishes(lh, tmp_path):
    run, home, ws, srv = lh
    _setup(lh, tmp_path)
    srv.script += [json.dumps({"type": "ask_user", "content": "文件叫什么名字?"}, ensure_ascii=False),
                   tool_call("workspace.write_file", path="answer.txt", content="A"), FINAL]
    p = run("run", "创建一个文件", check=False)
    assert p.returncode != 0 and "waiting_user" in p.stdout
    assert "learning-harness resume" in p.stdout and not (ws / "answer.txt").exists()
    rid = re.search(r"(run_[0-9a-f]+)", p.stdout).group(1)
    p = run("resume", rid, "--answer", "answer.txt")
    assert (ws / "answer.txt").read_text(encoding="utf-8") == "A"
    assert "answer.txt" in json.dumps(srv.requests[-1], ensure_ascii=False)   # 回答确实传到了模型


def test_cli_benchmark_refuses_to_claim_an_effect_with_empty_memory(lh, tmp_path):
    run, home, ws, srv = lh
    _setup(lh, tmp_path)
    ok = json.dumps({"type": "final", "content": "ok"})
    tasks = tmp_path / "bench.json"
    tasks.write_text(json.dumps([{"task_id": "t1", "goal": "say ok", "task_type": "file_task",
                                  "acceptance": {"output_contains": {"text": "ok"}}}]), encoding="utf-8")
    srv.script += [ok, ok]                                                 # 无记忆 1 次 + 有记忆 1 次
    p = run("benchmark", "--tasks", str(tasks), "--runs", "1")
    assert "无记忆(baseline)" in p.stdout and "有记忆(candidate)" in p.stdout
    assert "无法评估" in p.stdout and "初步有效" not in p.stdout            # 记忆库是空的: 不能说"有效"

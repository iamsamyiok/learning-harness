# -*- coding: utf-8 -*-
"""api — 本地 Web 界面与 HTTP API(§16 / §39)。

安全边界(§17.2): 只应监听 127.0.0.1; 所有写操作要求 JSON 请求体 + 同源 Origin,
跨站请求被拒绝; 任何响应都不返回密钥。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel

from .. import __version__
from ..application.run_service import Harness
from ..core import errors
from ..core.config import HarnessConfig
from ..evaluation.metrics import compute_all_metrics
from ..providers.openai_compatible_chat import ChatProvider

UI_PATH = os.path.join(os.path.dirname(__file__), "..", "ui", "static", "index.html")


class RunIn(BaseModel):
    goal: str
    acceptance: dict = {}
    task_type: str | None = None
    learn: bool | None = None
    use_memory: bool = True
    workspace: str | None = None


class ResumeIn(BaseModel):
    answer: str


class ReasonIn(BaseModel):
    reason: str = ""


class FeedbackIn(BaseModel):
    verdict: str = "ok"


class PromoteIn(BaseModel):
    to: str
    experiment: str | None = None


def _run_summary(h: Harness, run: dict) -> dict:
    rid = run["id"]
    evals = h.evaluations.for_run(rid)
    latest = next((e["result"] for e in evals if e["evaluator_type"] == "deterministic"), {})
    injected = []
    for ev in h.events.timeline(rid, limit=5000):
        if ev["event_type"] == "memory.retrieved":
            injected = ev["payload"].get("injected", [])
        if ev["event_type"] == "reflection.completed":
            latest = {**latest, "reflection": ev["payload"]}
    return {**run, "acceptance": latest, "memory_injected": injected}


def create_app(cfg: HarnessConfig | None = None, provider_factory=None,
               reflector_factory=None, data_dir: str | None = None) -> FastAPI:
    cfg = cfg or HarnessConfig.load()
    h = Harness(cfg, provider_factory=provider_factory, reflector_factory=reflector_factory,
                data_dir=data_dir)
    h.recover()
    app = FastAPI(title="learning-harness", version=__version__, docs_url="/api/docs")
    app.state.harness = h
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def same_origin_writes(request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            origin = request.headers.get("origin")
            if origin:
                host = request.headers.get("host", "")
                if not any(origin == f"{scheme}://{host}" for scheme in ("http", "https")):
                    return JSONResponse({"detail": "跨站请求被拒绝"}, status_code=403)
            if "application/json" not in request.headers.get("content-type", ""):
                return JSONResponse({"detail": "写操作必须使用 application/json"}, status_code=415)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.exception_handler(errors.HarnessError)
    async def harness_error(request: Request, exc: errors.HarnessError):
        return JSONResponse(exc.to_dict(), status_code=400)

    def guarded(fn):
        try:
            return fn()
        except errors.HarnessError as exc:
            raise HTTPException(status_code=400, detail=exc.message_safe) from exc

    # ── 概览 ──
    @app.get("/", response_class=HTMLResponse)
    def index():
        with open(UI_PATH, encoding="utf-8") as f:
            return f.read()

    @app.get("/api/settings")
    def settings():
        return cfg.redacted()

    @app.post("/api/models/test")
    async def test_model():
        p = cfg.executor()
        if not p:
            raise HTTPException(400, "未配置执行模型")
        return await ChatProvider(p).test_connection()

    @app.get("/api/tools")
    def tools():
        return h._registry(cfg.resolved_workspace()).specs()

    @app.get("/api/health")
    def health():
        from ..memory.advanced import health_metrics
        approvals = []
        for prop in h.proposals.list():
            approvals.extend(h.approvals.all_for(prop["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        return health_metrics(h.proposals.list(), h.memory.list_items(), approvals)

    @app.get("/api/curriculum")
    def curriculum(max_tasks: int = 8):
        from ..learning.curriculum import generate_curriculum
        runs = [{"status": r["status"], "end_reason": r.get("end_reason", "")}
                for r in h.runs.list(limit=100)]
        return generate_curriculum(h.proposals.list(), h.memory.list_items(),
                                   runs, max_tasks=max(1, min(int(max_tasks), 20)))

    @app.get("/api/dashboard")
    def dashboard():
        from ..evaluation.dashboard import build_dashboard, runs_with_tokens
        approvals = []
        for prop in h.proposals.list():
            approvals.extend(h.approvals.all_for(prop["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        return build_dashboard(h.proposals.list(), h.memory.list_items(),
                               approvals, runs_with_tokens(h.db))

    @app.get("/api/metrics")
    def metrics():
        runs = []
        for run in h.runs.list(limit=200):
            summary = _run_summary(h, run)
            runs.append({"passed": summary["acceptance"].get("passed"),
                         "latency_ms": summary["acceptance"].get("latency_ms"),
                         "memory_injected": bool(summary["memory_injected"]),
                         "error_code": "" if run["status"] == "succeeded" else run["status"]})
        return compute_all_metrics(runs)

    # ── 任务与运行 ──
    @app.get("/api/tasks")
    def list_tasks():
        return h.tasks.list()

    @app.get("/api/runs")
    def list_runs(limit: int = 30, status: str | None = None):
        return h.runs.list(limit=max(1, min(int(limit), 200)), status=status)

    @app.post("/api/runs")
    def create_run(body: RunIn):  # 同步端点: FastAPI 在线程池里执行, 请求期间任务持续运行
        if not body.goal.strip() or len(body.goal) > 20000:
            raise HTTPException(400, "goal 不能为空且不超过 20000 字符")
        workspace = body.workspace
        if workspace:
            # Web API 不得把授权工作区扩大到配置之外(CSRF/误操作防线);
            # CLI 的 --workspace 是本机用户显式选择, 不受此限。
            from pathlib import Path
            root = Path(cfg.resolved_workspace()).resolve()
            target = Path(workspace).resolve()
            if target != root and root not in target.parents:
                raise HTTPException(400, "workspace 必须位于已授权工作区之内")
            workspace = str(target)
        out = asyncio.run(h.execute(body.goal, body.acceptance, body.task_type,
                                    use_memory=body.use_memory, learn=body.learn,
                                    workspace=workspace))
        return out

    @app.get("/api/runs/{rid}")
    def get_run(rid: str):
        run = h.runs.get(rid)
        if not run:
            raise HTTPException(404, "运行不存在")
        return _run_summary(h, run)

    @app.get("/api/runs/{rid}/events")
    def run_events(rid: str):
        return h.events.timeline(rid, limit=2000)

    @app.get("/api/runs/{rid}/replay")
    def replay(rid: str):
        return h.replay(rid)

    @app.post("/api/runs/{rid}/cancel")
    def cancel(rid: str):
        return {"cancel_requested": h.cancel(rid)}

    @app.post("/api/runs/{rid}/resume")
    def resume(rid: str, body: ResumeIn):
        return asyncio.run(h.resume(rid, body.answer))

    @app.post("/api/runs/{rid}/feedback")
    def feedback(rid: str, body: FeedbackIn):
        if body.verdict not in ("ok", "bad"):
            raise HTTPException(400, "verdict 必须是 ok 或 bad")
        if not h.runs.get(rid):
            raise HTTPException(404, "运行不存在")
        h.evaluations.record(rid, "user", {}, {"user_confirmed": body.verdict == "ok"})
        h.events.append(rid, "evaluation.user_feedback", {"verdict": body.verdict})
        return {"recorded": body.verdict}

    @app.post("/api/export")
    def export():
        return h.export()

    # ── 学习候选 ──
    @app.get("/api/proposals")
    def list_proposals(status: str | None = None):
        h.expiry.sweep_expired_proposals()
        return h.proposals.list(status=status)

    @app.post("/api/proposals/{pid}/approve")
    def approve(pid: str):
        return guarded(lambda: h.governance.approve(pid))

    @app.post("/api/proposals/{pid}/reject")
    def reject(pid: str, body: ReasonIn):
        return guarded(lambda: h.governance.reject(pid, body.reason))

    @app.post("/api/proposals/{pid}/revoke")
    def revoke(pid: str, body: ReasonIn):
        return guarded(lambda: h.governance.revoke_proposal(pid, body.reason))

    # ── 记忆 ──
    @app.get("/api/memory")
    def list_memory(status: str | None = None):
        h.expiry.expire_memory()
        return h.memory.list_items(status=status)

    @app.get("/api/memory/{mid}/versions")
    def memory_versions(mid: str):
        return h.memory.versions(mid)

    @app.post("/api/memory/{mid}/rollback")
    def rollback(mid: str, body: ReasonIn):
        return guarded(lambda: h.governance.rollback_memory(mid, body.reason))

    @app.post("/api/memory/{mid}/retire")
    def retire(mid: str, body: ReasonIn):
        return guarded(lambda: h.governance.retire_memory(mid, body.reason))

    @app.post("/api/memory/{mid}/forget")
    def forget(mid: str, body: ReasonIn):
        return guarded(lambda: h.governance.forget_memory(mid, body.reason))

    @app.post("/api/memory/{mid}/restore")
    def restore(mid: str):
        return guarded(lambda: h.governance.restore_memory(mid))

    @app.post("/api/memory/{mid}/promote")
    def promote(mid: str, body: PromoteIn):
        return guarded(lambda: h.governance.promote_evidence(
            mid, body.to, {"experiment_id": body.experiment} if body.experiment else {}))

    return app

# -*- coding: utf-8 -*-
"""api — 本地 Web 界面与 HTTP API(§16 / §39)。

安全边界(§17.2): 只应监听 127.0.0.1; 所有写操作要求 JSON 请求体 + 同源 Origin,
跨站请求被拒绝; 任何响应都不返回密钥。
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import os
import threading
import time
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse,
                               PlainTextResponse, StreamingResponse)
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel

from .. import __version__
from ..application.run_service import Harness
from ..core import errors
from ..core.config import (PRESETS, HarnessConfig, ProviderConfig,
                           api_key_header_safe, sanitize_api_key, write_key_env)
from ..core.activity import ActivityCenter, learning_decision_lines
from ..core.logsys import export_text, log_event, logs_dir, read_recent, recent_errors
from ..evaluation.metrics import compute_all_metrics
from ..evaluation.plain_check import infer_task_type, parse_check_text
from ..providers.openai_compatible_chat import ChatProvider

UI_PATH = os.path.join(os.path.dirname(__file__), "..", "ui", "static", "index.html")


class _BodySizeCapMiddleware:
    """写请求体有界(纯 ASGI, 在解析前拦截): 无上限时超大 JSON 全量载入
    涨内存, 超长字段还会落盘(实测 30MB api_key 被存进 keys.env)。
    文档导入给大一点额度; 其余写操作 2MB 足够。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") not in (
                "POST", "PUT", "DELETE", "PATCH"):
            await self.app(scope, receive, send)
            return
        cap = (8 * 1024 * 1024 if scope.get("path") == "/api/documents/import"
               else 2 * 1024 * 1024)
        chunks, total = [], 0
        while True:
            msg = await receive()
            if msg["type"] == "http.disconnect":
                return
            if msg["type"] != "http.request":
                continue
            chunk = msg.get("body", b"")
            total += len(chunk)
            if total > cap:
                body = json.dumps(
                    {"detail": f"提交内容太大了(上限 {cap // (1024 * 1024)}MB), "
                               "请拆小一点再试", "code": "BODY_TOO_LARGE"},
                    ensure_ascii=False).encode("utf-8")
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type",
                                         b"application/json; charset=utf-8"),
                                        (b"content-length",
                                         str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
            chunks.append(chunk)
            if not msg.get("more_body"):
                break
        replayed = False

        async def _receive():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks),
                        "more_body": False}
            return await receive()
        await self.app(scope, _receive, send)


class RunIn(BaseModel):
    goal: str
    acceptance: dict = {}
    # 0.13.0: 用户直接用自己的话写怎么检查做对了; 后端转确定性验收,
    # 判不了的不伪造通过。旧 acceptance JSON 仍兼容。
    check_text: str | None = None
    # task_type 界面已移除, 后端自动推断; 旧请求带了仍可工作(兼容)。
    task_type: str | None = None
    learn: bool | None = None
    use_memory: bool = True
    workspace: str | None = None
    # 防重复提交: 同一编号重复发送只执行一次, 返回同一结果。
    client_request_id: str | None = None


class ResumeIn(BaseModel):
    answer: str


class ReasonIn(BaseModel):
    reason: str = ""


class FeedbackIn(BaseModel):
    verdict: str = "ok"


class SettingsIn(BaseModel):
    """网页设置表单。api_key 只写本机 keys.env, 响应永不回显。"""
    preset: str | None = None          # modelscope | openrouter | ark | custom
    base_url: str | None = None
    model_name: str | None = None
    api_key: str | None = None         # 留空 = 不改已保存的 Key
    thinking: str | None = None        # auto | disabled | enabled
    memory_embedding: str | None = None
    memory_embedding_model: str | None = None
    memory_embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    # 联网搜索 Key(可选, 不填走无 Key 渠道; 只写 keys.env 不回显)
    keenable_api_key: str | None = None
    tavily_api_key: str | None = None
    exa_api_key: str | None = None
    brave_api_key: str | None = None
    jina_api_key: str | None = None
    language: str | None = None
    workspace_root: str | None = None
    auto_check_update: bool | None = None
    dreaming_enabled: bool | None = None
    preview_full_width: bool | None = None


class SessionIn(BaseModel):
    title: str = ""


class RenameIn(BaseModel):
    title: str


class ChatIn(BaseModel):
    text: str
    check_text: str | None = None
    learn: bool | None = None
    use_memory: bool = True


class ScheduleIn(BaseModel):
    name: str
    prompt: str = ""
    daily_at: str | None = None
    interval_minutes: int | None = None


class ConfirmIn(BaseModel):
    confirm_id: str
    approved: bool = False
    answer: str = ""


_SKIPPED_LABELS = {"low_relevance": "和这次任务关系不大", "duplicate": "和已用的经验重复",
                   "budget": "这次用不完", "namespace_mismatch": "不是这个项目的经验",
                   "expired": "已经过期", "trial_exhausted": "试用次数用完了"}


def _files_out(out: dict) -> list[dict]:
    """生成/修改的文件 → 可点击预览链接(0.14.1)。"""
    from urllib.parse import quote
    files = []
    for p in out.get("artifacts") or []:
        rel = str(p).replace("\\", "/").lstrip("/")
        if rel:
            files.append({"path": rel,
                          "preview_url": "/preview/" + quote(rel, safe="/")})
    return files


def _public_out(out: dict) -> dict:
    """界面/接口不暴露内部代码: 反思原因只给人话, 错误只给人话说明,
    没用上经验的原因换成人话。内部代码只进日志。"""
    out = dict(out)
    refl = dict(out.get("reflection") or {})
    refl.pop("reason", None)
    if refl:
        out["reflection"] = refl
    out.pop("error_code", None)
    out["files"] = _files_out(out)
    skipped = out.get("memory_skipped") or {}
    if isinstance(skipped, dict):
        out["memory_skipped"] = {_SKIPPED_LABELS.get(k, "这次没用上"): v
                                  for k, v in skipped.items()}
    return out


class PromptOptimizeIn(BaseModel):
    candidate_guidance: str | None = None
    tasks: list[dict] | None = None


class GraphExtractIn(BaseModel):
    preview: bool = False


class EvolveIn(BaseModel):
    tasks: list[dict] | None = None
    variants: int = 3
    seed: int | None = None


class DreamIn(BaseModel):
    preview: bool = False


class DocumentImportIn(BaseModel):
    name: str = "未命名文档.md"
    text: str
    preview: bool = False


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
    task = h.tasks.get(run.get("task_id", "")) or {}
    return {**run, "goal": task.get("goal", ""), "acceptance": latest,
            "memory_injected": injected}


def create_app(cfg: HarnessConfig | None = None, provider_factory=None,
               reflector_factory=None, data_dir: str | None = None) -> FastAPI:
    cfg = cfg or HarnessConfig.load()
    h = Harness(cfg, provider_factory=provider_factory, reflector_factory=reflector_factory,
                data_dir=data_dir)
    h.recover()
    activity = ActivityCenter(log_fn=lambda stage, level, msg: log_event(stage, level, msg))
    activity.publish("startup", "正在启动, 检查配置和工作文件夹", waiting_for="启动")
    _ex = cfg.executor()
    _cfg_ok = bool(_ex and _ex.resolved_api_key)
    activity.publish("config",
                     "配置检查通过, 模型已就绪" if _cfg_ok else "配置还没填好, 去设置里选渠道填 Key",
                     done=True)
    activity.publish("startup", "准备好了, 可以开始", done=True)
    app = FastAPI(title="learning-harness", version=__version__, docs_url="/api/docs")
    app.state.harness = h
    app.state.activity = activity
    def _schedule_path():
        # 定时任务存本实例 data_dir, 不用全局默认目录: 多实例/测试隔离,
        # 后台线程也不会去读用户主目录的任务文件(Windows 文件锁/串扰)
        return os.path.join(h.data_dir, "schedules.json")
    # 定时任务后台线程: 每分钟检查到期任务, 到点自动跑(轨迹照常进学习);
    # 同一循环顺带检查空闲 dreaming(F): 到间隔且用户空闲够久才整理,
    # 产物经合同准入; 失败只记日志不拖垮服务。
    def _maybe_dream():
        import datetime as _dt
        from ..memory.dreaming import DreamState, dreaming_path, should_dream
        state = DreamState(dreaming_path(h.data_dir))
        rows = h.db.query(
            "SELECT MAX(started_at) FROM runs")
        last_activity = rows[0][0] if rows else None
        verdict = should_dream(
            _dt.datetime.now(_dt.timezone.utc),
            last_run_at=state.status()["last_run_at"],
            last_activity_at=last_activity,
            interval_hours=getattr(cfg, "dreaming_interval_hours", 24.0),
            idle_minutes=getattr(cfg, "dreaming_idle_minutes", 30.0),
            enabled=getattr(cfg, "dreaming_enabled", True))
        if not verdict["due"]:
            activity.set_background("dreaming", "idle",
                                    "空闲整理待命: " + str(verdict.get("reason_label") or "还没到时间"))
            return
        activity.publish("dreaming", "空闲整理记忆中", waiting_for="整理记忆",
                         background="dreaming")
        from ..sdk import LearningHarness
        sdk = LearningHarness(
            data_dir=h.data_dir,
            namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            sdk.dream(trigger="idle")
            activity.publish("dreaming", "记忆整理完了", done=True, background="dreaming")
        finally:
            sdk.close()

    def _scheduler_loop():
        from ..scheduler import Scheduler
        while True:
            time.sleep(60)
            try:
                def _run(task):
                    name = task.get("name") or "定时任务"
                    activity.publish("scheduler", f"定时任务「{name}」正在做",
                                     waiting_for="定时任务", background="scheduler")
                    try:
                        out = asyncio.run(h.execute(task.get("prompt") or name))
                    except Exception:
                        activity.publish("scheduler", f"定时任务「{name}」没做成, 已记日志",
                                         done=True, level="ERROR", background="scheduler")
                        raise
                    activity.publish("scheduler", f"定时任务「{name}」做完了",
                                     done=True, background="scheduler")
                    return str(out.get("reply") or out.get("status") or "完成")[:500]
                Scheduler(_schedule_path()).run_due(_run)
                activity.set_background("scheduler", "idle", "定时任务待命, 每分钟检查一次")
            except Exception:
                activity.set_background("scheduler", "idle", "定时任务检查出错, 已记日志")
            try:
                _maybe_dream()
            except Exception as e:
                log_event("dreaming", "ERROR",
                          f"空闲整理失败: {type(e).__name__}: {e}",
                          code="DREAMING_FAILED")
    if os.environ.get("LEARNING_HARNESS_NO_SCHEDULER") != "1":
        threading.Thread(target=_scheduler_loop, daemon=True).start()
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])
    app.add_middleware(_BodySizeCapMiddleware)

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

    @app.middleware("http")
    async def request_log(request: Request, call_next):
        started = time.monotonic()
        try:
            resp = await call_next(request)
        except Exception as exc:  # 全局兜底: 任何未预料错误都不崩服务
            log_event("ui", "ERROR", f"{request.method} {request.url.path} 出错: "
                      f"{type(exc).__name__}: {exc}", code="INTERNAL")
            return JSONResponse(
                {"detail": "出了点问题, 已经记到日志里。可以重试; 还不行就打开"
                           "「日志」页把日志发给 Muse 排查。",
                 "code": "INTERNAL"}, status_code=500)
        ms = int((time.monotonic() - started) * 1000)
        level = "ERROR" if resp.status_code >= 500 else (
            "WARN" if resp.status_code >= 400 else "INFO")
        # 轮询接口每秒一次, 正常响应不写日志刷屏(出错/慢才记)
        _polling = request.url.path in ("/api/activity", "/api/activity/stream",
                                        "/api/logs", "/api/sessions")
        if request.url.path.startswith("/api/") and not (
                _polling and resp.status_code < 400 and ms < 1000):
            log_event("ui", level, f"{request.method} {request.url.path} "
                      f"-> {resp.status_code} ({ms}ms)",
                      code="" if resp.status_code < 400 else f"HTTP_{resp.status_code}")
        return resp

    @app.exception_handler(errors.HarnessError)
    async def harness_error(request: Request, exc: errors.HarnessError):
        log_event("system", "ERROR", exc.message_safe, code=exc.code)
        return JSONResponse(exc.to_dict(), status_code=400)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        log_event("ui", "WARN", f"{request.url.path} 输入不合要求",
                  code="BAD_INPUT")
        return JSONResponse(
            {"detail": "填的内容有问题, 检查一下再试。", "code": "BAD_INPUT"},
            status_code=422)

    @app.exception_handler(Exception)
    async def unhandled_error(request: Request, exc: Exception):
        log_event("system", "ERROR", f"{type(exc).__name__}: {exc}",
                  code="INTERNAL")
        return JSONResponse(
            {"detail": "出了点问题, 已经记到日志里。可以重试; 还不行就打开"
                       "「日志」页把日志发给 Muse 排查。",
             "code": "INTERNAL"}, status_code=500)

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
        d = cfg.redacted()
        ex = cfg.executor()
        d["load_warning"] = cfg.load_warning
        d["version"] = __version__
        d["auto_check_update"] = cfg.auto_check_update
        d["preview_full_width"] = cfg.preview_full_width
        d["workspace_effective"] = cfg.resolved_workspace()
        d["has_api_key"] = bool(ex and ex.resolved_api_key)
        d["has_embedding_api_key"] = any(
            os.environ.get(e) for e in ("EMBEDDING_API_KEY",
                                        "SILICONFLOW_API_KEY",
                                        "CLOUDFLARE_API_TOKEN"))
        from ..tools.web import web_channels
        d["web_channels"] = web_channels()
        d["presets"] = {k: {"label": v["label"], "base_url": v["base_url"],
                            "model_name": v["model_name"], "key_hint": v.get("key_hint", ""),
                            "thinking": v.get("thinking", "auto")}
                        for k, v in PRESETS.items()}
        return d

    @app.post("/api/settings")
    def save_settings(body: SettingsIn):
        """网页里直接配置, 不用回黑窗口。Key 只进 keys.env, 不回显。"""
        def apply_common():
            """与模型无关的设置: 校验+应用。部分保存与完整保存共用,
            避免两条路径校验不一致(实测: 只选工作文件夹曾被误报
            「请填写模型接口地址」, 根目录 / 曾被接受为工作区,
            javascript: 嵌入地址与 10 万字模型名曾原样落盘)。"""
            if body.memory_embedding:
                if body.memory_embedding not in ("hash", "semantic", "siliconflow",
                                                 "cloudflare", "remote", "off"):
                    raise HTTPException(400, "记东西的方式选得不对")
                pass  # 校验阶段不落内存, 全部通过后统一应用(见下)
            if body.memory_embedding_model:
                model = body.memory_embedding_model.strip()
                if len(model) > 200:
                    raise HTTPException(400, "嵌入模型名太长了, 检查一下是不是粘错了")
            if body.memory_embedding_base_url:
                url = body.memory_embedding_base_url.strip().rstrip("/")
                if not url.startswith(("http://", "https://")) or len(url) > 500:
                    raise HTTPException(400, "嵌入接口地址要以 http:// 或 https:// 开头")
            if body.language:
                lang = body.language.strip().lower()
                if not lang.startswith(("zh", "en")):
                    raise HTTPException(400, "语言只能选中文或 English")
            if body.auto_check_update is not None:
                cfg.auto_check_update = bool(body.auto_check_update)
            if body.dreaming_enabled is not None:
                cfg.dreaming_enabled = bool(body.dreaming_enabled)
            if body.preview_full_width is not None:
                cfg.preview_full_width = bool(body.preview_full_width)
            # 全部校验通过后统一应用, 任一字段非法不污染内存配置
            if body.memory_embedding:
                cfg.memory_embedding = body.memory_embedding
            if body.memory_embedding_model:
                cfg.memory_embedding_model = body.memory_embedding_model.strip()
            if body.memory_embedding_base_url:
                cfg.memory_embedding_base_url = \
                    body.memory_embedding_base_url.strip().rstrip("/")
            if body.language:
                cfg.language = ("en" if body.language.strip().lower().startswith("en")
                                else "zh")
            if body.workspace_root:
                root = os.path.expanduser(body.workspace_root.strip())
                # 根目录当工作区 = 整个文件系统都在信任区内, 边界失效
                if os.path.dirname(root.rstrip("/\\")) == root.rstrip("/\\") or root in ("/", "\\"):
                    raise HTTPException(400, "不能把整个磁盘根目录当工作文件夹, "
                                             "选一个专门干活的文件夹")
                if os.path.exists(root) and not os.path.isdir(root):
                    raise HTTPException(400, "这个路径是个文件, 不是文件夹, 换一个文件夹路径")
                try:
                    os.makedirs(root, exist_ok=True)
                except OSError as exc:
                    raise HTTPException(
                        400, "这个文件夹建不了, 换一个你能正常使用的文件夹") from exc
                cfg.workspace_root = root
            for _field, _env in (("keenable_api_key", "KEENABLE_API_KEY"),
                                 ("tavily_api_key", "TAVILY_API_KEY"),
                                 ("exa_api_key", "EXA_API_KEY"),
                                 ("brave_api_key", "BRAVE_API_KEY"),
                                 ("jina_api_key", "JINA_API_KEY"),
                                 ("embedding_api_key", "SILICONFLOW_API_KEY")):
                _val = getattr(body, _field)
                if _val:
                    _k = sanitize_api_key(_val)
                    if not api_key_header_safe(_k):
                        raise HTTPException(400, "Key 里有奇怪字符, 请只粘贴纯 Key 本体")
                    write_key_env(_env, _k)

        def finish(model_name="", base_url="", thinking="auto", has_key=False):
            try:
                cfg.save(cfg.source_path)
            except OSError as exc:
                log_event("config", "ERROR", f"保存设置失败: {exc}", code="CONFIG_SAVE")
                raise HTTPException(500, "设置没保存上, 原因记到日志里了") from exc
            log_event("config", "INFO", "网页设置已保存",
                      context={"model": model_name} if model_name else {})
            r = getattr(h, "retriever", None)
            if r is not None:
                for attr, val in (("embedding_mode", cfg.memory_embedding),
                                  ("embedding_model", cfg.memory_embedding_model),
                                  ("embedding_base_url", cfg.memory_embedding_base_url)):
                    if hasattr(r, attr):
                        setattr(r, attr, val)
            return {"saved": True, "workspace_effective": cfg.resolved_workspace(),
                    "model_name": model_name, "base_url": base_url,
                    "thinking": thinking, "memory_embedding": cfg.memory_embedding,
                    "has_api_key": has_key,
                    "auto_check_update": cfg.auto_check_update,
                    "dreaming_enabled": cfg.dreaming_enabled,
                    "preview_full_width": cfg.preview_full_width,
                    "version": __version__}

        provider_fields = (body.preset or body.base_url or body.model_name
                           or body.api_key or body.thinking)
        common_fields = (body.workspace_root or body.language
                         or body.memory_embedding or body.memory_embedding_model
                         or body.memory_embedding_base_url
                         or body.auto_check_update is not None
                         or body.dreaming_enabled is not None
                         or body.preview_full_width is not None
                         or body.keenable_api_key or body.tavily_api_key
                         or body.exa_api_key
                         or body.brave_api_key or body.jina_api_key
                         or body.embedding_api_key)
        # 只改与模型无关的设置时不要求模型配置齐全(首次配置先选
        # 工作文件夹/语言是正常顺序, 不该被模型表单挡住)
        if common_fields and not provider_fields:
            apply_common()
            ex = cfg.executor()
            return finish(ex.model_name if ex else "", ex.base_url if ex else "",
                          ex.thinking if ex else "auto",
                          bool(ex and ex.resolved_api_key))
        preset = PRESETS.get(body.preset or "", {})
        ex = cfg.executor()
        base_url = (body.base_url or preset.get("base_url")
                    or (ex.base_url if ex else "")).strip()
        model_name = (body.model_name or preset.get("model_name")
                      or (ex.model_name if ex else "")).strip()
        if not base_url or not model_name:
            raise HTTPException(400, "请填写模型接口地址和模型名")
        if not base_url.startswith(("http://", "https://")) or len(base_url) > 500:
            raise HTTPException(400, "模型接口地址要以 http:// 或 https:// 开头")
        if len(model_name) > 200:
            raise HTTPException(400, "模型名太长了, 检查一下是不是粘错了")
        thinking = body.thinking or preset.get("thinking") or (ex.thinking if ex else "auto")
        if thinking not in ("auto", "disabled", "enabled"):
            raise HTTPException(400, "思考模式只能选: 自动 / 关闭 / 开启")
        key_env = preset.get("key_env") or (ex.api_key_env if ex else "") or "LLM_API_KEY"
        if body.api_key:
            key = sanitize_api_key(body.api_key)
            if not api_key_header_safe(key):
                raise HTTPException(400, "Key 里有奇怪字符, 请只粘贴纯英文数字的 Key 本体")
            write_key_env(key_env, key)
        provider = ProviderConfig(
            id=body.preset or (ex.id if ex else "custom"), role="executor",
            base_url=base_url, model_name=model_name, api_key_env=key_env,
            proxy=preset.get("proxy", ex.proxy if ex else "auto"), thinking=thinking,
            max_tokens=int(preset.get("max_tokens", ex.max_tokens if ex else 2048)))
        apply_common()  # 先校验公共字段, 失败时不污染内存中的 provider
        cfg.providers = [p for p in cfg.providers if p.role != "executor"] + [provider]
        return finish(model_name, provider.base_url, thinking,
                      bool(provider.resolved_api_key))

    # ── 版本更新(0.15.1): 界面检查/一键更新, 只走 PyPI 官方源 ──
    _update_cache: dict = {}
    _update_lock = threading.Lock()

    def _check_update_cached(force: bool = False) -> dict:
        from ..core.update import check_update
        with _update_lock:
            if _update_cache and not force:
                return dict(_update_cache)
            result = check_update()
            _update_cache.clear()
            _update_cache.update(result)
            return dict(result)

    if cfg.auto_check_update and os.environ.get("LEARNING_HARNESS_NO_UPDATE_CHECK") != "1":
        threading.Thread(target=lambda: _check_update_cached(), daemon=True).start()

    @app.get("/api/update/check")
    def update_check(force: bool = False):
        activity.publish("update", "正在检查有没有新版本", waiting_for="检查更新",
                         background="update")
        result = _check_update_cached(force=force)
        activity.publish("update",
                         ("有新版 " + str(result.get("latest_version")) + ", 可以在设置里更新")
                         if result.get("update_available") else "版本检查完了, 已是最新",
                         done=True, background="update")
        result["auto_check_update"] = cfg.auto_check_update
        return result

    @app.post("/api/update/apply")
    def update_apply():
        from ..core.config import app_dir
        from ..core.update import apply_update
        activity.publish("update", "正在更新, 别关页面", waiting_for="更新",
                         background="update")
        with _update_lock:
            result = apply_update(str(app_dir()), h.data_dir, cfg.source_path)
            activity.publish("update",
                             "更新好了, 重启后生效" if result.get("ok")
                             else "更新没成功, 不影响使用",
                             done=True, background="update",
                             level="INFO" if result.get("ok") else "WARN")
            if result.get("ok"):
                _update_cache.clear()
            return result

    # ── 全过程可感知(0.18.1): 当前阶段+后台状态+事件时间线 ──
    @app.get("/api/activity")
    def activity_snapshot():
        return activity.snapshot()

    @app.get("/api/activity/stream")
    def activity_stream():
        import json as _ajson
        def gen():
            last = 0
            while True:
                snap = activity.snapshot()
                for ev in activity.events_since(last):
                    last = ev["seq"]
                    yield ("event: activity\ndata: "
                           + _ajson.dumps(ev, ensure_ascii=False) + "\n\n")
                yield ("event: snapshot\ndata: "
                       + _ajson.dumps(snap, ensure_ascii=False) + "\n\n")
                time.sleep(1.0)  # 1 秒心跳: 无空白等待
        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no"})

    # ── 文件预览(0.14.1): 生成的 HTML/图片/文本点开就能看, 不用起服务器 ──
    @app.get("/preview/{path:path}")
    def preview_file(path: str):
        import mimetypes
        from ..tools.workspace import ToolError, resolve_in_workspace
        try:
            target = resolve_in_workspace(cfg.resolved_workspace(), path,
                                          must_exist=True)
        except ToolError:
            log_event("ui", "WARN", f"预览被拦截(路径不合法): {path[:120]}",
                      code="PREVIEW_BLOCKED")
            raise HTTPException(404, "这个文件找不到, 可能已被移动或删除。")
        if not target.is_file():
            raise HTTPException(404, "这不是一个文件。")
        media, _ = mimetypes.guess_type(target.name)
        media = media or "application/octet-stream"
        if media.startswith("text/") or media in ("application/json",
                                                  "image/svg+xml"):
            media += "; charset=utf-8"
        previewable = media.split(";")[0] in (
            "text/html", "text/plain", "text/css", "text/javascript",
            "application/javascript", "application/json", "text/markdown",
            "image/png", "image/jpeg", "image/gif", "image/webp",
            "image/svg+xml", "application/pdf")
        log_event("ui", "INFO", f"预览文件: {path[:120]}",
                  context={"media": media})
        # CSP sandbox: 用户生成的 HTML 在隔离源里跑, 脚本可用但碰不到本机 API
        return FileResponse(
            target, media_type=media,
            filename=target.name,
            content_disposition_type="inline" if previewable else "attachment",
            headers={"Content-Security-Policy":
                     "sandbox allow-scripts allow-modals allow-popups"})

    # ── 日志/排查(0.13.0) ──
    @app.get("/api/logs")
    def logs(limit: int = 200, level: str | None = None, stage: str | None = None):
        return {"dir": str(logs_dir()),
                "items": read_recent(limit=limit, level=level, stage=stage),
                "recent_errors": recent_errors(5)}

    @app.get("/api/logs/export")
    def logs_export(limit: int = 500):
        return PlainTextResponse(
            export_text(limit=limit),
            headers={"Content-Disposition":
                     "attachment; filename=learning-harness-logs.txt"})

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

    @app.get("/api/meta")
    def meta_status():
        """元策略现状: 现行参数 + 策略演进(ALMA 融合)。"""
        from ..learning.meta_strategy import (MetaArchive, archive_path,
                                             strategy_from_config)
        archive = MetaArchive(archive_path(h.data_dir))
        return {"strategy": strategy_from_config(cfg),
                "evolution": archive.evolution()}

    @app.post("/api/meta/optimize")
    def meta_optimize():
        """优化学习方式: 归因→候选→配对对照→胜出才生效, 全程入档。
        不执行模型代码, 只小步调参; 无对照胜出不改现行策略。"""
        from ..learning.meta_strategy import (MetaArchive, archive_path,
                                             run_meta_cycle)
        from ..memory.advanced import health_metrics
        approvals = []
        for prop in h.proposals.list():
            approvals.extend(h.approvals.all_for(prop["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        health = health_metrics(h.proposals.list(), h.memory.list_items(),
                                approvals)
        result = run_meta_cycle(
            cfg, h.memory.list_items(), health=health,
            archive=MetaArchive(archive_path(h.data_dir)),
            save_config=lambda c: c.save(getattr(c, "_source_path", None)))
        if result["decision"]["action"] == "adopt":
            eff = result["effective"]
            h.strategy = eff
            h.retriever.min_relevance = eff["min_relevance"]
            h.retriever.top_k = eff["top_k"]
            h.retriever.type_priority_scale = eff["type_priority_scale"]
            h.retriever.relevance_weight = eff["relevance_weight"]
            h.retriever.utility_weight = eff["utility_weight"]
        ev = result["evaluation"] or {}
        plain = {"adopt": "对照胜出, 新的学习方式已生效",
                 "rollback": "对照发现变差, 已保留原来的学习方式",
                 "keep": "这次没有更好的调整, 保持原来的学习方式"}[
                     result["decision"]["action"]]
        return {"plain": plain, "decision": result["decision"],
                "changes": result["candidate"]["changes"],
                "rationale": result["candidate"]["rationale"],
                "evaluation": {k: ev.get(k) for k in
                               ("tasks", "current_hits", "candidate_hits",
                                "verdict")},
                "strategy": result["effective"]}

    @app.get("/api/prompt")
    def prompt_status():
        """提示模板现状(C): 生效版指导 + 版本演进。"""
        from ..learning.context_evolution import PromptArchive, archive_path
        archive = PromptArchive(archive_path(h.data_dir))
        active = archive.active()
        return {"active_version": active.get("version"),
                "guidance": archive.active_guidance(),
                "evolution": archive.evolution()}

    @app.post("/api/prompt/optimize")
    def prompt_optimize(body: PromptOptimizeIn):
        """优化提示词: 候选与现版同题对照(确定性验收), 胜出才生效。

        不带 tasks 时只提候选并存档, 不生效 —— 无对照不换模板。"""
        import uuid as _uuid
        from ..learning.context_evolution import (PromptArchive,
                                                 archive_path,
                                                 run_prompt_cycle,
                                                 signals_from_outcomes)
        rows = []
        for r in h.db.query(
                "SELECT result_json FROM evaluations "
                "WHERE evaluator_type='deterministic' "
                "ORDER BY rowid DESC LIMIT 100"):
            try:
                rows.append({"passed": json.loads(
                    r[0] or "{}").get("passed")})
            except ValueError:
                continue

        def runner(guidance, task):
            ws = os.path.join(h.data_dir, "prompt-eval",
                              _uuid.uuid4().hex[:12])
            os.makedirs(ws, exist_ok=True)
            out = asyncio.run(h.execute(
                str(task.get("goal") or ""), task.get("acceptance") or {},
                task.get("task_type"), use_memory=False, learn=False,
                workspace=ws, prompt_guidance=guidance, use_graph=False))
            return {**out, "_workspace": ws}

        archive = PromptArchive(archive_path(h.data_dir))
        result = run_prompt_cycle(
            archive, candidate_guidance=body.candidate_guidance,
            signals=signals_from_outcomes(rows), tasks=body.tasks,
            runner=runner if body.tasks else None, source="api")
        ev = result["evaluation"] or {}
        plain = {"adopt": "对照胜出, 新的提示词已生效",
                 "rollback": "对照发现变差, 已保留原来的提示词",
                 "keep": "这次没有更好的提示词, 保持原样"}[
                     result["decision"]["action"]]
        if not body.tasks and result["decision"]["action"] == "keep":
            plain = "已提出候选并存档; 没有对照任务集, 不会直接换提示词"
        return {"plain": plain, "decision": result["decision"],
                "rationale": result["rationale"],
                "evaluation": {k: ev.get(k) for k in
                               ("tasks", "current_passed",
                                "candidate_passed", "verdict")},
                "active_version": archive.active().get("version"),
                "guidance": archive.active_guidance()}

    @app.post("/api/prompt/rollback")
    def prompt_rollback(body: ReasonIn | None = None):
        """提示词退回上一版(历史保留)。"""
        from ..learning.context_evolution import PromptArchive, archive_path
        archive = PromptArchive(archive_path(h.data_dir))
        try:
            entry = archive.rollback()
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"plain": "提示词已退回上一版",
                "active_version": entry["version"],
                "guidance": archive.active_guidance()}

    @app.get("/api/graph")
    def graph_report():
        """经验图概览(D): 任务/经验/技能节点与关系。"""
        h.graph.sync_from_db()
        return h.graph.report()

    @app.get("/api/graph/search")
    def graph_search(goal: str = "", hops: int = 2):
        """图检索: 关键词种子 + 一跳/两跳关系扩展。"""
        h.graph.sync_from_db()
        return h.graph.search(goal, hops=max(0, min(int(hops), 2)))

    @app.post("/api/graph/extract")
    def graph_extract(body: GraphExtractIn):
        """整理经验图: 跨任务经验候选, 证据达标经合同准入。"""
        from ..sdk import LearningHarness
        sdk = LearningHarness(
            data_dir=h.data_dir,
            namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            results = sdk.graph_extract(publish=not body.preview)
        finally:
            sdk.close()
        published = sum(
            1 for r in results
            if (r.get("disposition") or [{}])[0].get("status") == "monitored")
        return {"plain": (f"整理出 {len(results)} 条跨任务经验候选, "
                          f"{published} 条已通过合同进入试用"),
                "candidates": results}

    @app.get("/api/evolve")
    def evolve_status():
        """受控自改现状(E): 现行基因组(参数+指导)与家谱。"""
        from ..learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 current_genome)
        from ..learning.context_evolution import PromptArchive
        from ..learning.context_evolution import archive_path as prompt_path
        archive = EvolutionArchive(archive_path(h.data_dir))
        return {"genome": current_genome(
                    cfg, PromptArchive(prompt_path(h.data_dir))),
                "lineage": archive.lineage()}

    @app.post("/api/evolve/run")
    def evolve_run(body: EvolveIn):
        """跑一轮受控自改: 采样父代→变异→配对对照→胜出才采纳。

        不带 tasks 时指导维度无对照, 含指导变异的候选不会生效
        (未对照不搭车); 参数维度用现有记忆做检索对照。"""
        import uuid as _uuid
        from ..learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 run_evolution_cycle)
        from ..learning.context_evolution import (PromptArchive,
                                                 signals_from_outcomes)
        from ..learning.context_evolution import archive_path as prompt_path
        from ..memory.advanced import health_metrics
        approvals = []
        for prop in h.proposals.list():
            approvals.extend(h.approvals.all_for(prop["id"]))
        for m in h.memory.list_items():
            approvals.extend(h.approvals.all_for(m["id"]))
        health = health_metrics(h.proposals.list(), h.memory.list_items(),
                                approvals)
        rows = []
        for r in h.db.query(
                "SELECT result_json FROM evaluations "
                "WHERE evaluator_type='deterministic' "
                "ORDER BY rowid DESC LIMIT 100"):
            try:
                rows.append({"passed": json.loads(
                    r[0] or "{}").get("passed")})
            except ValueError:
                continue

        def runner(guidance, task):
            ws = os.path.join(h.data_dir, "prompt-eval",
                              _uuid.uuid4().hex[:12])
            os.makedirs(ws, exist_ok=True)
            out = asyncio.run(h.execute(
                str(task.get("goal") or ""), task.get("acceptance") or {},
                task.get("task_type"), use_memory=False, learn=False,
                workspace=ws, prompt_guidance=guidance, use_graph=False))
            return {**out, "_workspace": ws}

        archive = EvolutionArchive(archive_path(h.data_dir))
        result = run_evolution_cycle(
            cfg, archive, memories=h.memory.list_items(), health=health,
            prompt_signals=signals_from_outcomes(rows),
            prompt_tasks=body.tasks,
            prompt_runner=runner if body.tasks else None,
            prompt_archive=PromptArchive(prompt_path(h.data_dir)),
            save_config=lambda c: c.save(getattr(c, "_source_path", None)),
            variants=max(1, min(int(body.variants or 3), 5)),
            seed=body.seed)
        if result["decision"]["action"] == "adopt":
            eff = result["effective"]["params"]
            h.strategy = eff
            h.retriever.min_relevance = eff["min_relevance"]
            h.retriever.top_k = eff["top_k"]
            h.retriever.type_priority_scale = eff["type_priority_scale"]
            h.retriever.relevance_weight = eff["relevance_weight"]
            h.retriever.utility_weight = eff["utility_weight"]
        plain = {"adopt": "对照胜出, 新一代学习方式已生效",
                 "rollback": "对照发现变差, 已保留原来的学习方式",
                 "keep": "这次变异没有胜过现行方式, 保持原样(已入档)"}[
                     result["decision"]["action"]]
        return {"plain": plain, "decision": result["decision"],
                "parent_id": result["parent_id"],
                "variants": [{
                    "kind": (v["variant"] or {}).get("kind"),
                    "decision": v["decision"],
                    "verdict": (v["evaluation"] or {}).get("verdict"),
                    "fitness": (v["evaluation"] or {}).get("fitness")}
                    for v in result["variants"]],
                "effective": result["effective"],
                "lineage": archive.lineage()}

    @app.post("/api/evolve/rollback")
    def evolve_rollback(body: ReasonIn | None = None):
        """统一基因组退回上一代生效版(参数+指导一起退)。"""
        from ..learning.archive_evolution import (EvolutionArchive,
                                                 archive_path,
                                                 rollback_evolution)
        from ..learning.context_evolution import PromptArchive
        from ..learning.context_evolution import archive_path as prompt_path
        try:
            result = rollback_evolution(
                cfg, EvolutionArchive(archive_path(h.data_dir)),
                prompt_archive=PromptArchive(prompt_path(h.data_dir)),
                save_config=lambda c: c.save(
                    getattr(c, "_source_path", None)))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        eff = result["effective"]["params"]
        h.strategy = eff
        h.retriever.min_relevance = eff["min_relevance"]
        h.retriever.top_k = eff["top_k"]
        return {"plain": "已退回上一代学习方式", **result}

    @app.get("/api/embedding")
    def embedding_status_endpoint(probe: bool = False):
        """嵌入通道状态(F): 配置/实际生效/回退原因, 人话 hint。"""
        from ..memory.embedding import embedding_status
        return embedding_status(
            getattr(cfg, "memory_embedding", "hash"), probe=probe)

    @app.get("/api/dream")
    def dream_status():
        """空闲巩固状态(F): 上次整理与开关/间隔。"""
        from ..memory.dreaming import DreamState, dreaming_path
        return {**DreamState(dreaming_path(h.data_dir)).status(),
                "enabled": getattr(cfg, "dreaming_enabled", True),
                "interval_hours": getattr(cfg, "dreaming_interval_hours",
                                          24.0),
                "idle_minutes": getattr(cfg, "dreaming_idle_minutes", 30.0)}

    @app.post("/api/dream/run")
    def dream_run(body: DreamIn):
        """手动整理记忆: 跨任务经验+通用规则候选经合同准入。"""
        from ..sdk import LearningHarness
        sdk = LearningHarness(
            data_dir=h.data_dir,
            namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            return sdk.dream(publish=not body.preview, trigger="manual")
        finally:
            sdk.close()

    @app.post("/api/documents/import")
    def document_import(body: DocumentImportIn):
        """文档入记忆图(F): 切分脱敏→合同准入→经验图。"""
        from ..sdk import LearningHarness, LearningHarnessError
        sdk = LearningHarness(
            data_dir=h.data_dir,
            namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            return sdk.import_document(body.name, body.text,
                                       publish=not body.preview)
        except LearningHarnessError as e:
            raise HTTPException(400, str(e)) from e
        finally:
            sdk.close()

    @app.get("/api/onboarding")
    def onboarding():
        from ..onboarding import onboarding_status
        return onboarding_status(h.cfg)

    @app.get("/api/schedules")
    def list_schedules():
        from ..scheduler import Scheduler
        return Scheduler(_schedule_path()).list_tasks()

    @app.post("/api/schedules")
    def create_schedule(body: ScheduleIn):
        from ..scheduler import Scheduler, SchedulerError
        try:
            return Scheduler(_schedule_path()).add_task(body.name, body.prompt,
                                        daily_at=body.daily_at,
                                        interval_minutes=body.interval_minutes)
        except SchedulerError as e:
            raise HTTPException(400, str(e))

    @app.delete("/api/schedules/{tid}")
    def delete_schedule(tid: str):
        from ..scheduler import Scheduler
        return {"deleted": Scheduler(_schedule_path()).remove_task(tid)}

    @app.post("/api/preferences/learn")
    def learn_preference(body: ChatIn):
        """普通对话偏好自动学习: 识别偏好/纠正, 经学习合同准入。"""
        from ..learning.preference import learn_preferences_from_text
        return learn_preferences_from_text(body.text, proposals=h.proposals,
                                           memory=h.memory)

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
        runs = h.runs.list(limit=max(1, min(int(limit), 200)), status=status)
        for r in runs:  # 历史列表要显示任务内容, 不是一串编号
            task = h.tasks.get(r.get("task_id", "")) or {}
            r["goal"] = task.get("goal", "")
        return runs

    _seen_requests: dict[str, dict] = {}
    _inflight_requests: set[str] = set()
    _seen_lock = threading.Lock()

    @app.post("/api/runs")
    def create_run(body: RunIn):  # 同步端点: FastAPI 在线程池里执行, 请求期间任务持续运行
        goal = (body.goal or "").strip()
        if not goal:
            raise HTTPException(400, "先写一下想让它做什么")
        if len(goal) > 20000:
            raise HTTPException(400, "内容太长了, 分几次发吧(最多 20000 字)")
        req_id = (body.client_request_id or "").strip()[:80]
        if req_id:
            with _seen_lock:
                cached = _seen_requests.get(req_id)
                if cached is None and req_id in _inflight_requests:
                    # 并发重复提交: 先到者还没跑完, 后到者不能再执行一遍
                    # (副作用不可重放), 明确告知正在做。
                    raise HTTPException(409, "这个任务正在做, 不用重复提交")
                if cached is None:
                    _inflight_requests.add(req_id)
            if cached is not None:
                return {**cached, "duplicate": True}
        try:
            workspace = body.workspace
            if workspace:
                # Web API 不得把授权工作区扩大到配置之外(CSRF/误操作防线);
                # CLI 的 --workspace 是本机用户显式选择, 不受此限。
                from pathlib import Path
                root = Path(cfg.resolved_workspace()).resolve()
                target = Path(workspace).resolve()
                if target != root and root not in target.parents:
                    raise HTTPException(400, "只能在设置里定的文件夹里干活")
                workspace = str(target)
            # 人话检查标准 → 确定性验收; 判不了的如实带回界面, 不伪造通过
            parsed = parse_check_text(body.check_text, goal=goal)
            acceptance = {**(body.acceptance or {}), **parsed["acceptance"]}
            task_type = body.task_type or infer_task_type(goal)
            log_event("ui", "INFO", "收到新任务", context={
                "goal_chars": len(goal), "task_type": task_type,
                "checks": len(acceptance),
                "undecidable": len(parsed["undecidable"])})
            try:
                out = asyncio.run(h.execute(goal, acceptance, task_type,
                                            use_memory=body.use_memory, learn=body.learn,
                                            workspace=workspace))
            except Exception as exc:
                log_event("model", "ERROR", f"任务执行出错: {type(exc).__name__}: {exc}",
                          code="RUN_FAILED")
                raise HTTPException(
                    502, "这次没做成, 原因已经记到日志里。可以点重试; "
                         "一直不行就打开「日志」页发给 Muse 排查。") from exc
            out = {**out, "check_understood": parsed["understood"],
                   "check_undecidable": parsed["undecidable"],
                   "check_state": parsed.get("state", ""),
                   "check_hint": parsed.get("hint", ""),
                   "task_type": task_type}
            stage = "acceptance" if acceptance else "system"
            log_event(stage, "INFO" if out.get("passed") is not False else "WARN",
                      f"任务完成 status={out.get('status')} passed={out.get('passed')}",
                      code="" if out.get("passed") is not False else "CHECK_FAILED",
                      context={"run_id": out.get("run_id", "")})
            out = _public_out(out)
            if req_id:
                with _seen_lock:
                    if len(_seen_requests) > 200:
                        _seen_requests.clear()
                    _seen_requests[req_id] = out
            return out
        finally:
            if req_id:
                with _seen_lock:
                    _inflight_requests.discard(req_id)

    @app.get("/api/runs/{rid}")
    def get_run(rid: str):
        run = h.runs.get(rid)
        if not run:
            raise HTTPException(404, "运行不存在")
        return _run_summary(h, run)

    @app.get("/api/runs/{rid}/events")
    def run_events(rid: str, format: str = "raw"):
        rows = h.events.timeline(rid, limit=2000)
        if format == "normalized":
            # lh.event/1 标准化事件流(脱敏+人话阶段), 供外部 Agent 消费;
            # 默认 raw 保持旧契约不变。
            from ..core.events import normalize_event
            return [normalize_event(rid, r["event_type"], r["payload"],
                                    seq=r["seq"], ts=r["created_at"])
                    for r in rows]
        return rows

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

    @app.get("/api/memory/{mid}/timeline")
    def memory_timeline(mid: str):
        """时序图谱(A): 生效/版本/取代/失效演变时间线。"""
        timeline = h.memory.timeline(mid)
        if timeline is None:
            raise HTTPException(404, "这条记忆不存在。")
        return timeline

    @app.get("/api/skills")
    def list_skills():
        """技能进化(B): 版本/分层/演示教训/强度/弱技能。"""
        from ..learning.skill_evolution import evolution_report
        from ..learning.skill_library import skill_stats
        records = h.memory.skill_records()
        return {"skills": skill_stats(h.memory.list_items(), records),
                "evolution": evolution_report(h.memory.list_items(), records)}

    @app.get("/api/skills/{mid}/evolution")
    def skill_evolution(mid: str):
        from ..learning.skill_evolution import evolution_report
        item = h.memory.get(mid)
        if not item:
            raise HTTPException(404, "这个技能不存在。")
        report = evolution_report([item], h.memory.skill_records(mid))
        return {**report, "timeline": h.memory.timeline(mid)}

    @app.post("/api/skills/{mid}/repair-candidate")
    def skill_repair_candidate(mid: str):
        """只生成修复候选预览, 不发布: 保留新版须留出验证+合同准入。"""
        from ..learning.skill_evolution import repair_candidate
        item = h.memory.get(mid)
        if not item:
            raise HTTPException(404, "这个技能不存在。")
        lessons = [r["payload"] for r in
                   h.memory.skill_records(mid, kind="lesson")]
        candidate = repair_candidate(item, lessons)
        if candidate is None:
            raise HTTPException(400, "这条记忆不是带步骤的技能。")
        return {"candidate": candidate, "held_out_required": True,
                "note": "候选未发布; 留出确定性验收过门槛并经合同准入才保留"}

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


    # ── 0.14.0 会话内核: 多轮聊天(SSE 实时步骤 + 确认卡 + 停止) ──
    import json as _json
    import queue as _queue
    _pending_confirms: dict[str, dict] = {}
    app.state.pending_confirms = _pending_confirms  # 便于测试/排查查看等待中的确认
    _confirm_lock = threading.Lock()

    @app.post("/api/sessions")
    def create_session(body: SessionIn):
        return h.sessions.create(body.title)

    @app.get("/api/sessions")
    def list_sessions(limit: int = 50):
        return h.sessions.list(limit=max(1, min(int(limit), 200)))

    @app.get("/api/sessions/{sid}")
    def get_session(sid: str):
        sess = h.sessions.get(sid)
        if not sess:
            raise HTTPException(404, "这个对话不存在, 可能已被删除。")
        return {**sess, "messages": h.sessions.messages(sid)}

    @app.patch("/api/sessions/{sid}")
    def rename_session(sid: str, body: RenameIn):
        sess = h.sessions.rename(sid, body.title.strip())
        if not sess:
            raise HTTPException(404, "这个对话不存在, 可能已被删除。")
        return sess

    @app.delete("/api/sessions/{sid}")
    def delete_session(sid: str):
        return {"deleted": h.sessions.delete(sid)}

    @app.post("/api/sessions/{sid}/stop")
    def stop_session(sid: str):
        return {"stopped": h.stop_session(sid)}

    @app.post("/api/sessions/{sid}/confirm")
    def confirm_action(sid: str, body: ConfirmIn):
        with _confirm_lock:
            pending = _pending_confirms.get(body.confirm_id)
        if not pending or pending["session_id"] != sid:
            raise HTTPException(404, "这个确认已经过期了。")
        pending["approved"] = body.approved
        pending["answer"] = body.answer
        pending["event"].set()
        return {"ok": True}

    @app.post("/api/sessions/{sid}/messages")
    def chat_message(sid: str, body: ChatIn):
        """SSE: 实时推送它在做什么(思考/用工具/用上经验), 危险操作弹确认卡,
        最后分段推送回复。渠道不支持流式时整段到达, 步骤仍实时。"""
        text = (body.text or "").strip()
        if not text:
            raise HTTPException(400, "先写一下想说什么")
        if len(text) > 20000:
            raise HTTPException(400, "内容太长了, 分几次发吧(最多 20000 字)")
        if not h.sessions.get(sid):
            raise HTTPException(404, "这个对话不存在, 可能已被删除。")
        try:
            from ..learning.preference import learn_preferences_from_text
            learn_preferences_from_text(text, proposals=h.proposals, memory=h.memory)
        except Exception:
            pass  # 偏好学习失败不挡聊天
        events: _queue.Queue = _queue.Queue()

        def sink(event_type, payload):
            events.put((event_type, payload))

        def confirm_fn(kind, detail):
            cid = f"c{int(time.time()*1000)}-{threading.get_ident()}"
            pending = {"session_id": sid, "event": threading.Event(),
                       "approved": False, "answer": ""}
            with _confirm_lock:
                _pending_confirms[cid] = pending
            events.put(("confirm_required",
                        {"confirm_id": cid, "kind": kind, "detail": str(detail)[:500]}))
            pending["event"].wait(timeout=600)  # 等用户点确认, 超时按拒绝
            with _confirm_lock:
                _pending_confirms.pop(cid, None)
            if kind == "ask_user":
                return pending["answer"]
            return pending["approved"]

        def worker():
            try:
                out = asyncio.run(h.chat_turn(
                    sid, text, check_text=body.check_text, learn=body.learn,
                    use_memory=body.use_memory, confirm_fn=confirm_fn, event_sink=sink))
                events.put(("final", _public_out(out)))
            except Exception as exc:
                log_event("model", "ERROR", f"聊天出错: {type(exc).__name__}: {exc}",
                          code="CHAT_FAILED")
                events.put(("error", {"detail": "这次没做成, 原因已经记到日志里。"
                                       "可以重试; 一直不行就打开「日志」页发给 Muse 排查。"}))
            finally:
                events.put((None, None))

        threading.Thread(target=worker, daemon=True).start()
        # 实时阶段(2026-12-21): 每个内部事件翻人话即时推, 不攒批;
        # 1 秒无事件发心跳(已用时间/卡在等什么/可停止), 界面不再只剩一个点在动。
        from ..harness.progress import (estimate_remaining_ms, estimate_steps,
                                        format_elapsed, humanize_event)
        expected_steps = estimate_steps(text, bool(body.check_text))

        def stream():
            started = time.monotonic()
            steps_done = 0
            streamed_reply = False
            current = {"phase": "retrieving", "text": "正在找以前的经验",
                       "waiting_for": "找经验", "done": False, "detail": ""}

            def frame(event, data):
                return ("event: " + event + "\ndata: "
                        + _json.dumps(data, ensure_ascii=False) + "\n\n")

            def stage_frame(event, stage):
                elapsed_ms = int((time.monotonic() - started) * 1000)
                _now = _dt.datetime.now().astimezone()
                return frame(event, {**stage, "elapsed_ms": elapsed_ms,
                                     "at": _now.isoformat(),
                                     "clock": _now.strftime("%H:%M:%S"),
                                     "elapsed_text": format_elapsed(elapsed_ms),
                                     "steps_done": steps_done,
                                     "expected_steps": expected_steps,
                                     "eta_ms": estimate_remaining_ms(
                                         elapsed_ms, steps_done, expected_steps),
                                     "can_cancel": True})

            yield stage_frame("status", current)  # 首事件立即发, 不等找经验
            while True:
                try:
                    event_type, payload = events.get(timeout=1.0)
                except _queue.Empty:
                    # 心跳: 说清还在等什么、等了多久; 等确认时不催
                    wait = current.get("waiting_for") or "下一步"
                    hint = (f"等{wait}中, 已用 "
                            f"{format_elapsed(int((time.monotonic() - started) * 1000))}"
                            + ("" if current.get("phase") == "waiting_user"
                               else ", 可以点停止"))
                    yield stage_frame("status", {**current, "text": hint})
                    continue
                if event_type is None:
                    break
                if event_type == "confirm_required":
                    current = {"phase": "waiting_user", "text": "等你确认",
                               "waiting_for": "你点确认", "done": False, "detail": ""}
                    yield frame("confirm", payload)
                    yield stage_frame("status", current)
                elif event_type == "reply.ready":
                    # 回复先行: 检查已过, 总结经验在后面, 先把回复给用户看
                    reply = payload.get("reply") or payload.get("question") or ""
                    if reply and not streamed_reply:
                        streamed_reply = True
                        for i in range(0, len(reply), 48):
                            yield frame("delta", {"text": reply[i:i + 48]})
                    if payload.get("will_reflect"):
                        current = {"phase": "reflecting",
                                   "text": "正在总结这次的经验(回复已经先给你看了)",
                                   "waiting_for": "总结经验", "done": False, "detail": ""}
                        yield stage_frame("status", current)
                elif event_type == "final":
                    for line in learning_decision_lines(payload.get("reflection")):
                        activity.publish("learning", line, done=True)
                        yield stage_frame("step", {"phase": "learning", "text": line,
                                                   "waiting_for": "", "done": True,
                                                   "detail": ""})
                    reply = payload.get("reply") or payload.get("question") or ""
                    if reply and not streamed_reply:
                        for i in range(0, len(reply), 48):
                            yield frame("delta", {"text": reply[i:i + 48]})
                    yield frame("done", {**payload,
                                         "elapsed_ms": int((time.monotonic() - started) * 1000),
                                         "steps_done": steps_done,
                                         "expected_steps": expected_steps})
                elif event_type == "error":
                    yield frame("error", payload)
                else:
                    stage = humanize_event(event_type, payload)
                    if stage is None:
                        continue
                    activity.publish(stage["phase"], stage["text"],
                                     waiting_for=stage.get("waiting_for", ""),
                                     done=stage["done"],
                                     detail=stage.get("detail", ""))
                    if stage["done"]:
                        if stage["phase"] != "done":
                            steps_done += 1
                        yield stage_frame("step", stage)
                    else:
                        current = stage
                        yield stage_frame("status", stage)
                        # 工具/思考的开始也进步骤流(做完那行会带 ✓ 与结果摘要)
                        if stage["phase"] in ("tool", "thinking"):
                            yield stage_frame("step", stage)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store",
                                          "X-Accel-Buffering": "no"})

    return app

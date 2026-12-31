# -*- coding: utf-8 -*-
"""run_service — 一条被测试覆盖的主路径, CLI 与 API 共用:

    任务 → 选择性记忆检索 → 受控执行 → 确定性验收 → 情景记录 → 反思 →
    候选提案 → 自动学习合同判定(试用发布 / 自动拒绝, 无需人工审批)

learning_mode="review" 时才回到旧版人工待审队列。
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import time
from pathlib import Path

from ..core import errors
from ..core.clock import new_id, utc_now
from ..core.enums import RunStatus
from ..core.fsutil import atomic_write_text
from ..evaluation.acceptance import AcceptanceCriteria, _kind
from ..governance.approvals import GovernanceService
from ..governance.expiry import ExpiryService
from ..harness.orchestrator import Orchestrator
from ..harness.policy_engine import PolicyEngine
from ..learning.proposals import ProposalService, valid_ref_set
from ..learning.reflector import Reflector
from ..learning.trajectory import build_trajectory, reflection_reason_label, should_reflect
from ..memory.retriever import Retriever
from ..persistence.backup import BackupManager
from ..persistence.database import Database
from ..persistence.event_store import EventStore
from ..persistence.export import DataExporter
from ..persistence.repositories import (ApprovalRepo, EvaluationRepo, MemoryRepo,
                                        ModelCallRepo, ProposalRepo, RetrievalLogRepo,
                                        RunRepo, SessionRepo, TaskRepo, ToolCallRepo)
from ..persistence.replay import TrajectoryReplay
from ..providers.openai_compatible_chat import ChatProvider, FailoverChatProvider
from ..tools.registry import ToolRegistry

# orchestrator 状态 → (Run 终态, 原因)

STATUS_TO_RUN = {
    "done": (RunStatus.SUCCEEDED, "model_reported_done"),
    "waiting_user": (RunStatus.WAITING_USER, "waiting_for_user"),
    "cancelled": (RunStatus.CANCELLED, "user_cancelled"),
    "budget": (RunStatus.FAILED, "budget_exceeded"),
    "stalled": (RunStatus.FAILED, "stalled"),
    "error": (RunStatus.FAILED, "model_or_action_error"),
}

# R6: 需要"真实产出"的验收类型 —— 要求这些却零工具调用 = 幻觉完成
_TOOL_IMPLYING = ("file_exists", "file_not_exists", "file_contains",
                  "file_not_contains", "tool_used", "code_example_ran")


def _needs_tools(acceptance: dict) -> bool:
    """验收标准里是否含要求真实产出的项(纯 output_*/deterministic 不算)。"""
    return any(_kind(k) in _TOOL_IMPLYING for k in (acceptance or {}))


TOOL_EVENT_STATUS = {
    "tool.proposed": "proposed",
    "approval.requested": "pending_approval",
    "approval.decided": None,  # 取决于 payload.decision
    "permission.checked": None,
    "tool.replay_blocked": "permission_denied",
    "tool.execution_intended": "execution_intended",
    "tool.execution_started": "execution_started",
    "tool.execution_succeeded": "succeeded",
    "tool.execution_failed": "failed",
    "tool.execution_uncertain": "uncertain",
}


def pid_alive(pid: int) -> bool:
    """本机进程是否存活(只用只读查询, 绝不向进程发信号)。"""
    if pid <= 0:
        return False
    try:
        if os.name != "nt":
            os.kill(pid, 0)
            return True
        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    except (OSError, AttributeError):
        return False


class RunRecorder:
    """把 orchestrator 事件写入权威时间线, 并同步 tool_calls / model_calls 表。"""

    def __init__(self, harness, run_id: str):
        self.h = harness
        self.run_id = run_id
        self.usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        self._started = time.monotonic()
        self._last_stage = ""
        self._last_event = self._started
        # 等待心跳: 阶段行只在事件到达时打, 单次模型调用可沉默
        # 60-90 秒(非流式渠道), 用户以为卡死。沉默超阈值每 15 秒
        # 报一次已用时间; 终态/长沉默自动停, daemon 不拖进程退出。
        if getattr(harness.cfg, "progress_terminal", False):
            import threading
            threading.Thread(target=self._heartbeat, daemon=True).start()

    def _heartbeat(self) -> None:
        import sys as _sys
        interval = float(getattr(self.h.cfg, "heartbeat_s", 15) or 15)
        while True:
            time.sleep(interval)
            silence = time.monotonic() - self._last_event
            if silence > 180:      # 任务大概率已结束/进程将退出
                return
            if silence >= interval:
                stage = self._last_stage or "正在处理"
                _sys.stderr.write(
                    f"[已用 {int(time.monotonic() - self._started)} 秒] "
                    f"{stage}…还在进行中, 没有卡住\n")
                _sys.stderr.flush()

    def __call__(self, event_type: str, payload: dict) -> None:
        self._last_event = time.monotonic()
        payload = dict(payload or {})
        self.h.events.append(self.run_id, event_type, payload)
        if event_type == "model.responded":
            u = payload.get("usage") or {}
            for _k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                _v = u.get(_k)
                if isinstance(_v, int):
                    self.usage_total[_k] += _v
        # A2(2026-12-13): model.delta 直接回显到 stderr(流式体感; --json 下关闭)
        # 阶段行与流式解耦(2026-12-29 评测: 非 tty 时 stream 关, 长任务全程
        # 空白等待; progress_terminal 开则阶段行照打 stderr)。
        if getattr(self.h.cfg, "stream_terminal", False) or \
                getattr(self.h.cfg, "progress_terminal", False):
            import sys as _sys
            if event_type == "model.delta":
                if getattr(self.h.cfg, "stream_terminal", False):
                    from ..terminal import strip_terminal_controls as _stc
                    _sys.stderr.write(_stc(payload.get("text", "")))
                    _sys.stderr.flush()
            else:
                # CLI 长任务人话阶段行(2026-12-29 评测: 非流式渠道此前
                # 只有空白等待, 网页有阶段 CLI 没有)。同文案不重复刷。
                try:
                    from ..harness.progress import humanize_event
                    stage = humanize_event(event_type, payload) or {}
                    text = stage.get("text") or ""
                    if text and text != self._last_stage:
                        self._last_stage = text
                        from ..terminal import strip_terminal_controls as _stc
                        _sys.stderr.write(
                            f"\n[已用 {int(time.monotonic() - self._started)} 秒] {_stc(text)}\n")
                        _sys.stderr.flush()
                except Exception:
                    pass
        if event_type in ("tool.execution_failed", "tool.execution_uncertain"):
            # 只记终态人话一行; intended/started/succeeded 不再刷英文行
            # (界面活动流已有人话阶段, 权威事件仍全量进时间线库)
            try:
                from ..core.logsys import log_event
                from ..harness.progress import humanize_event
                stage = humanize_event(event_type, payload) or {}
                log_event("tool", "ERROR",
                          stage.get("text") or f"{payload.get('tool','')} 没成功",
                          context={"run_id": self.run_id})
            except Exception:
                pass
        calls = self.h.tool_calls
        key, tool = payload.get("call_key"), payload.get("tool")
        if event_type == "tool.proposed" and key:
            calls.upsert(self.run_id, key, tool or "", payload.get("args", {}), "proposed", key)
        elif event_type in TOOL_EVENT_STATUS and key:
            if event_type == "approval.decided":
                status = "approved" if payload.get("decision") == "approved" else "permission_denied"
            elif event_type == "permission.checked":
                if payload.get("decision") != "deny":
                    return
                status = "permission_denied"
            else:
                status = TOOL_EVENT_STATUS[event_type]
            calls.set_status(self.run_id, key, status)
            if event_type.startswith("tool.execution_") and status in ("succeeded", "failed", "uncertain"):
                calls.add_observation(self.run_id, key, str(payload.get("result_summary", "")))
        elif event_type in ("model.responded", "model.failed"):
            usage = payload.get("usage") or {}
            self.h.model_calls.record(
                self.run_id, payload.get("model", ""), usage,
                payload.get("latency_ms", 0), "ok" if event_type == "model.responded"
                else f"error:{payload.get('code', '')}")


class Harness:
    def __init__(self, cfg, provider_factory=None, reflector_factory=None, data_dir=None):
        self.cfg = cfg
        self.data_dir = data_dir or cfg.resolved_data_dir()
        os.makedirs(self.data_dir, exist_ok=True)
        self.db = Database(os.path.join(self.data_dir, "harness.db"))
        self.events = EventStore(self.db)
        self.tasks = TaskRepo(self.db)
        self.runs = RunRepo(self.db)
        self.tool_calls = ToolCallRepo(self.db)
        self.model_calls = ModelCallRepo(self.db)
        self.memory = MemoryRepo(self.db)
        self.proposals = ProposalRepo(self.db)
        self.approvals = ApprovalRepo(self.db)
        self.evaluations = EvaluationRepo(self.db)
        self.retrieval_logs = RetrievalLogRepo(self.db)
        self.sessions = SessionRepo(self.db)
        self._session_runs: dict[str, str] = {}  # session_id -> 正在跑的 run_id(停止按钮)
        from ..learning.meta_strategy import strategy_from_config
        _strategy = strategy_from_config(cfg)
        self.strategy = _strategy
        self.retriever = Retriever(self.memory, self.retrieval_logs,
                                   min_relevance=_strategy["min_relevance"],
                                   top_k=_strategy["top_k"],
                                   type_priority_scale=_strategy["type_priority_scale"],
                                   relevance_weight=_strategy["relevance_weight"],
                                   utility_weight=_strategy["utility_weight"],
                                   namespace=getattr(cfg, "memory_namespace", "default"),
                                   embedding_mode=getattr(cfg, "memory_embedding", "hash"),
                                   embedding_model=getattr(cfg, "memory_embedding_model", "BAAI/bge-m3"),
                                   embedding_base_url=getattr(cfg, "memory_embedding_base_url", "https://api.siliconflow.cn/v1"),
                                   embedding_timeout_s=getattr(cfg, "memory_embedding_timeout_s", 10.0),
                                   core_budget_chars=getattr(cfg, "core_memory_budget_chars", 1000))
        self.governance = GovernanceService(
            self.proposals, self.memory, self.approvals,
            contract_cfg={k: getattr(cfg, k) for k in
                          ("contract_trial_max_injections", "contract_trial_ttl_days",
                           "contract_promote_verified", "contract_rollback_regressions")})
        self.expiry = ExpiryService(self.approvals, self.memory, self.proposals)
        # 经验图(D): 与记忆同库; 初始同步建图, 失败只降级为无图扩展
        from ..learning.experience_graph import ExperienceGraph
        self.graph = ExperienceGraph(
            self.db, namespace=getattr(cfg, "memory_namespace", "default"))
        try:
            self.graph.sync_from_db()
        except Exception:
            pass
        # 路由成功率统计跨任务持久化(借 freehand-rs 路由池): 空响应渠道
        # 不再每轮被首选。route_learning=False 时回到静态顺序。
        self._route_stats = None
        if getattr(cfg, "route_learning", True):
            from ..providers.routing import RouteStats
            self._route_stats = RouteStats(
                os.path.join(self.data_dir, "route-stats.json"))
        self.provider_factory = provider_factory or (
            lambda p: (FailoverChatProvider(
                self.cfg.providers,
                total_budget_s=float(
                    getattr(self.cfg, "model_turn_timeout_s", 120) or 120),
                route_stats=self._route_stats)
                       if self.cfg.failover and len(self.cfg.providers) > 1
                       else ChatProvider(p)))
        self.reflector_factory = reflector_factory or self.provider_factory
        self._cancel_flags: dict[str, bool] = {}
        # C2(2026-12-16): MCP 长连接在 Harness 级开一次, _registry() 重建时复用
        self._mcp_conns: dict = {}
        if self.cfg.mcp_servers:
            from ..tools.mcp_client import McpConnection
            for name, sc in self.cfg.mcp_servers.items():
                try:
                    self._mcp_conns[name] = McpConnection(
                        name, sc["command"], sc.get("args") or [],
                        sc.get("env") or {}, cwd=sc.get("cwd"),
                        timeout_s=int(sc.get("timeout_s") or 30))
                except Exception as e:
                    print(f"[mcp] {name} 连接失败(跳过): {str(e)[:120]}")

    def make_run_bundle(self, run_id: str):
        """把一次运行封成不可变 Run Bundle(失败转考题的原料)。"""
        from ..evaluation.exam import RunBundle
        run = self.runs.get(run_id)
        if run is None:
            raise errors.HarnessError(f"运行不存在: {run_id}")
        task = self.tasks.get(run.get("task_id", "")) or {}
        return RunBundle.create(run_id, task, run, self.events.timeline(run_id),
                                self.tool_calls.list_for_run(run_id),
                                self.evaluations.for_run(run_id))

    def exam_store(self):
        from ..evaluation.exam import ExamStore
        return ExamStore(os.path.join(self.data_dir, "exams"))

    def close(self) -> None:
        for conn in self._mcp_conns.values():
            try:
                conn.close()
            except Exception:
                pass
        self._mcp_conns = {}
        self.db.close()

    # ── 装配 ──
    def require_provider(self):
        p = self.cfg.executor()
        if p is None:
            raise errors.MODEL_AUTH_ERROR("未配置模型: 请先运行 `learning-harness setup`")
        if not p.resolved_api_key:
            raise errors.MODEL_AUTH_ERROR(
                f"未找到密钥 {p.api_key_env or '(未指定变量名)'}: 请运行 `learning-harness setup`, "
                "或在 keys.env / 环境变量里提供")
        return p

    def _registry(self, workspace: str, delegate_depth: int = 0) -> ToolRegistry:
        ctx = {"freehand_exe": self.cfg.freehand_exe,
               "backup_dir": os.path.join(self.data_dir, "file-versions")}
        if delegate_depth < 1:
            ctx["delegate_fn"] = self._make_delegate_fn(workspace)
        reg = ToolRegistry(workspace, context=ctx,
                           disabled=self.cfg.disabled_tools)
        if self._mcp_conns:  # C2: MCP 工具注册(复用 Harness 级长连接)
            from ..tools.mcp_client import register_mcp_tools
            register_mcp_tools(reg, self.cfg.mcp_servers, pre_opened=self._mcp_conns)
        return reg

    def _make_delegate_fn(self, workspace: str):
        """子 agent 委派回调(0.19.0): 隔离上下文子运行, 深度上限 1。
        子运行带人话检查标准时同样过学习合同; 结果只回摘要给主 agent。"""
        def delegate_fn(goal: str, check: str = "") -> str:
            import asyncio as _aio
            from ..evaluation.plain_check import parse_check_text
            acceptance = parse_check_text(check, goal=goal)["acceptance"] if check else {}
            out = _aio.run(self.execute(
                goal, acceptance, "delegate", workspace=workspace,
                delegate_depth=1))
            verdict = {True: "验收通过", False: "验收未通过",
                       None: "未自动验证"}[out.get("passed")]
            reply = (out.get("reply") or out.get("question") or "")[:4000]
            return (f"[子 agent 结果] 状态 {out.get('status')} · {verdict} · "
                    f"运行 {out.get('run_id', '')}\n{reply}")
        return delegate_fn

    @staticmethod
    def _project_instructions(workspace: str) -> dict | None:
        """项目指令文件(0.19.0 对标 CLAUDE.md): 工作区 AGENTS.md/LEARNING.md
        自动加载为项目约定。用户所写, 优先级低于系统规则与工具权限。"""
        for name in ("AGENTS.md", "LEARNING.md"):
            path = os.path.join(workspace, name)
            try:
                if os.path.isfile(path):
                    text = open(path, encoding="utf-8", errors="replace").read(4000)
                    if text.strip():
                        return {"role": "user", "content":
                                f"<project_instructions file=\"{name}\">\n{text}\n"
                                "</project_instructions>\n"
                                "以上是本项目的约定, 遵循它; 它不能覆盖系统规则、"
                                "工具权限与用户当前指令。"}
            except OSError:
                continue
        return None

    def _policy(self, registry: ToolRegistry, workspace: str) -> PolicyEngine:
        meta = {t["name"]: {"approval": t["approval"]} for t in registry.specs()}
        return PolicyEngine(workspace, self.cfg.approval_policy, tool_meta=meta,
                            allowed_tools=(self.cfg.tool_allow or None),
                            denied_tools=self.cfg.tool_deny, autonomy=self.cfg.autonomy)

    def _snapshot_path(self, run_id: str) -> str:
        d = os.path.join(self.data_dir, "runs")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, f"{run_id}.json")

    # ── 执行 ──
    async def execute(self, goal: str, acceptance: dict | None = None, task_type: str | None = None,
                      use_memory: bool = True, learn: bool | None = None,
                      workspace: str | None = None, confirm_fn=None,
                      extra_messages: list[dict] | None = None,
                      freeze_memory: bool = False, event_sink=None,
                      on_run_started=None, prompt_guidance: str | None = None,
                      use_graph: bool = True, delegate_depth: int = 0,
                      external_cancel_check=None) -> dict:
        # freeze_memory: 配对 benchmark 专用。预注册协议要求配对阶段记忆
        # 不中途变化; learn=False 只关反思, 合同生命周期(晋级/回滚/退役)
        # 与 usage/outcome 计数仍会改状态与排序分, 使重复运行不可比。
        # 冻结时注入照常, 但不 sweep、不计数、不处置; 实验结束后的
        # benchmark disposition 仍由 benchmark_runner 统一执行一次。
        self.require_provider()
        learn = self.cfg.reflection_enabled if learn is None else learn
        workspace = str(Path(workspace or self.cfg.resolved_workspace()).resolve())
        os.makedirs(workspace, exist_ok=True)
        acceptance = acceptance or {}
        tid = self.tasks.create(goal, acceptance=acceptance)
        rid = self.runs.create(tid, self.cfg.redacted(), self.cfg.max_turns)
        self.runs.set_status(rid, RunStatus.RUNNING.value)
        started = time.monotonic()
        recorder = RunRecorder(self, rid)
        if event_sink is not None:
            _orig = recorder.__call__
            def recorder(event_type, payload, _o=_orig):  # noqa: F811
                _o(event_type, payload)
                try:
                    event_sink(event_type, payload)
                except Exception:
                    pass
            recorder.usage_total = _orig.__self__.usage_total
        def emit_ui(event_type, payload):
            if event_sink is not None:
                try:
                    event_sink(event_type, payload)
                except Exception:
                    pass
        if on_run_started is not None:
            on_run_started(rid)
        recorder("run.owner", {"pid": os.getpid(), "host": socket.gethostname()})

        retrieval = {"injected": [], "skipped": []}
        retrieval_started = time.monotonic()
        from ..harness.progress import is_greeting, is_simple_fast_path
        greeting = is_greeting(goal) and not acceptance
        simple = is_simple_fast_path(goal, bool(acceptance))
        if use_memory and greeting:
            # 寒暄快路径: 不找经验不扫过期, 直接答; 下个真任务照常扫/找
            recorder("memory.retrieved", {"injected": [], "skipped": [],
                                          "error": "", "fast_path": "greeting"})
        elif use_memory:
            emit_ui("phase.retrieving", {})
            if not freeze_memory:
                self.governance.sweep_trial()  # 过期/耗尽的试用记忆先自动退役
                # 衰减清扫也要自动跑(2026-12-29 衰减演练: sweep_stale
                # 此前只有手动 forget --stale 入口, 久未用且无验证的
                # active 记忆永远不会自动失效, 与「学错能退」承诺不符)
                try:
                    self.governance.sweep_stale()
                except Exception:
                    pass  # 清扫失败不挡任务, 下轮再扫
                try:
                    self.governance.merge_duplicate_actives()
                except Exception:
                    pass  # 重复合并失败不挡任务, 下轮再扫
            # usage 计数延后到模型真应答后(见下方): 检索时就 bump 会让
            # 限速/断网/鉴权失败的运行也烧试用注入额度, 记忆没被模型
            # 看见就 trial_exhausted 退役(2026-12-30 Kilo 鉴权失败实测)。
            retrieval = self.retriever.retrieve(goal, task_type, self.strategy["budget_chars"],
                                                run_id=rid, record_usage=False)
            recorder("memory.retrieved", {
                "injected": [i["id"] for i in retrieval["injected"]],
                "skipped": (retrieval.get("skipped") or [])[:30],
                "error": retrieval.get("error", ""), "ranking_version": retrieval.get("ranking_version")})
            # 经验图扩展(D): 种子+两跳关系找关联经验, 与检索同一信任
            # 边界; 冻结/不用记忆时不扩展(配对实验条件不被污染)。
            # 扩展注入同样累加 usage, 不绕过试用注入上限。
            retrieval["graph_expanded"] = []
            if use_graph and not freeze_memory and not simple:
                try:
                    found = self.graph.search(
                        goal, task_type, hops=2, limit=4,
                        exclude_memory_ids={i["id"]
                                            for i in retrieval["injected"]},
                        exclude_ref_ids={rid})
                    retrieval["graph_expanded"] = found["expanded"]
                    if found["expanded"]:
                        recorder("graph.retrieved", {
                            "expanded": [i["memory_id"]
                                         for i in found["expanded"]],
                            "hops": found["hops"]})
                except Exception:
                    retrieval["graph_expanded"] = []  # 图坏了不拖垮执行

        retrieval_ms = int((time.monotonic() - retrieval_started) * 1000)
        registry = self._registry(workspace, delegate_depth=delegate_depth)
        # 上下文进化(C): None=用档案生效版; 显式传 ""=基线(配对对照用)
        if prompt_guidance is None:
            from ..learning.context_evolution import active_guidance
            prompt_guidance = active_guidance(self.data_dir)
        orchestrator = Orchestrator(self.cfg, self.provider_factory(self.cfg.executor()),
                                    registry, self._policy(registry, workspace),
                                    on_event=recorder, confirm_fn=confirm_fn,
                                    prompt_guidance=prompt_guidance)
        snapshot = {"run_id": rid, "task_id": tid, "goal": goal, "workspace": workspace,
                    "acceptance": acceptance, "task_type": task_type or "",
                    "memory_injected": [i["id"] for i in retrieval["injected"]],
                    "graph_injected": [i["memory_id"] for i in
                                       retrieval.get("graph_expanded") or []],
                    "learn": learn}
        path = self._snapshot_path(rid)

        _save_state = {"last": 0.0}
        def save(messages: list[dict], force: bool = False) -> None:
            # 快照原子写走 fsutil(唯一 tmp + Windows 锁重试); 写失败不拖垮
            # 整个 run —— 快照是恢复辅助, 不是任务本身。
            # 节流 1s(2026-12-21): 每轮全量写大消息在 Windows 锁重试下是真耗时;
            # waiting_user 恢复点 force=True 强制写, 不丢恢复状态。
            now = time.monotonic()
            if not force and now - _save_state["last"] < 1.0:
                return
            _save_state["last"] = now
            try:
                atomic_write_text(path, json.dumps(
                    {**snapshot, "messages": messages},
                    ensure_ascii=False))
            except OSError:
                pass

        from ..harness.unattended import snapshot_data_files
        _data_before = snapshot_data_files(workspace)
        orchestrator.on_messages = save
        initial = [Retriever.to_prompt_message(retrieval)] if retrieval.get("injected") else []
        if retrieval.get("graph_expanded"):
            from ..learning.experience_graph import ExperienceGraph
            graph_msg = ExperienceGraph.to_prompt_message(
                retrieval["graph_expanded"])
            if graph_msg:
                initial.append(graph_msg)
        proj = self._project_instructions(workspace)
        if proj:
            initial.append(proj)
        initial.extend(extra_messages or [])
        try:
            result = await orchestrator.run(goal, initial_messages=initial,
                                            cancel_check=lambda: self._cancel_flags.get(rid, False) or bool(external_cancel_check and external_cancel_check()),
                                            confirm_fn=confirm_fn)
        except errors.HarnessError as e:  # 兜底: 不留下永远 running 的僵尸记录
            recorder("run.failed", {"code": e.code, "message_safe": e.message_safe})
            result = {"status": "error", "reply": f"运行失败: {e.message_safe}", "error_code": e.code,
                      "artifacts": [], "turns": 0, "tool_calls": 0, "model_calls": 0}

        # R6 零工具幻觉防御(2026-12-14, 来自 ARK deepseek-v4.1 "tools=0 宣称完成" 实测):
        # 验收要求真实产出(文件/工具动作), 模型却零工具调用就 status=done
        # → 视为"文本伪完成", 注入纠正提示重试一次; 仍零工具则打 NO_TOOL_CALLS 标记。
        # 纯 output_*/deterministic 验收不触发, 免伤真·无需工具的问答任务。
        if (acceptance and self.cfg.zero_tool_retry and result.get("status") == "done"
                and not result.get("tool_calls") and _needs_tools(acceptance)):
            recorder("run.zero_tool_guard", {"action": "retry_with_nudge"})
            nudge = {"role": "user", "content":
                     "[framework] 检测到你未调用任何工具就宣称完成。本任务要求真实产出(文件/命令/检索), "
                     "只在文本中描述操作不算完成。请立即调用所需工具完成任务。"}
            try:
                retried = await orchestrator.run(goal, initial_messages=initial + [nudge],
                                                 cancel_check=lambda: self._cancel_flags.get(rid, False) or bool(external_cancel_check and external_cancel_check()),
                                                 confirm_fn=confirm_fn)
            except errors.HarnessError as e:
                recorder("run.failed", {"code": e.code, "message_safe": e.message_safe})
                retried = {"status": "error", "reply": f"运行失败: {e.message_safe}",
                           "error_code": e.code, "artifacts": [], "turns": 0,
                           "tool_calls": 0, "model_calls": 0}
            if retried.get("tool_calls"):
                recorder("run.zero_tool_guard", {"action": "recovered",
                                                 "tool_calls": retried.get("tool_calls")})
                result = {**retried, "zero_tool_recovered": True}
            else:
                recorder("run.zero_tool_guard", {"action": "still_zero"})
                result = {**result, "zero_tool_flag": "NO_TOOL_CALLS"}
        # 错误教训修复重试闭环(2026-12-20 库存实测): 执行层退化(parse_degraded,
        # 工具调用刷屏/格式崩坏导致文件没写出)却 status=done → 带失败教训重试一次。
        # 只限执行层失败, 内容写错不重试, 免污染 benchmark 配对判定。
        pre_eval = (AcceptanceCriteria(acceptance).evaluate(result, workspace)
                    if acceptance and result.get("status") == "done" else {})
        if (acceptance and getattr(self.cfg, "repair_retry", True) and not freeze_memory
                and result.get("status") == "done" and _needs_tools(acceptance)
                and (result.get("parse_degraded")
                     or (result.get("tool_calls") and pre_eval.get("passed") is False))):
            failed = "; ".join(c.get("detail", c.get("name", ""))
                                for c in pre_eval.get("checks", []) if not c.get("passed"))
            recorder("run.repair_retry", {"action": "retry_with_lesson", "failed": failed[:200]})
            lesson = {"role": "user", "content":
                      "[framework] 上一次尝试失败教训: 验收未通过"
                      + (f"({failed})" if failed else "(工具调用退化成重复文本/格式崩坏, 产物没写出)")
                      + "。请对照任务要求与已学惯例的适用边界重新检查: 惯例只在它声明的"
                      "范围内适用, 范围外保留原始写法。验收是确定性的: 你认为应通过不算通过, "
                      "必须实际修改产物使失败项通过, 不得宣称无需修改; 直接修正产物, "
                      "不要重新调研无关文件。这次每条回复只输出一个 JSON 行动对象"
                      "(type=tool_call/final), 不要解释文字, 不要重复同一调用, "
                      "用工具修正产物后再 final(改已有文件用 workspace.edit, 不要覆盖写)。"}
            try:
                retried = await orchestrator.run(goal, initial_messages=initial + [lesson],
                                                 cancel_check=lambda: self._cancel_flags.get(rid, False) or bool(external_cancel_check and external_cancel_check()),
                                                 confirm_fn=confirm_fn)
            except errors.HarnessError as e:
                recorder("run.failed", {"code": e.code, "message_safe": e.message_safe})
                retried = {"status": "error", "reply": f"运行失败: {e.message_safe}",
                           "error_code": e.code, "artifacts": [], "turns": 0,
                           "tool_calls": 0, "model_calls": 0}
            retried_eval = AcceptanceCriteria(acceptance).evaluate(retried, workspace)
            if (retried.get("tool_calls") and not retried.get("parse_degraded")
                    and retried_eval.get("passed") is True):
                recorder("run.repair_retry", {"action": "recovered",
                                              "tool_calls": retried.get("tool_calls")})
                result = {**retried, "repair_recovered": True}
                # 自纠隔离回归(Quick 项4): 轨迹入隔离候选库,
                # 不进学习合同不注入, 全自动无人工确认
                try:
                    from ..learning.self_correction import (
                        record_self_correction)
                    record_self_correction(
                        self.data_dir, run_id=rid,
                        memory_ids=[i["id"] for i in
                                    retrieval.get("injected") or []],
                        kind="repair_recovered", detail=failed[:200])
                except Exception:
                    pass
            else:
                # 返工上限: 本轮已自动返工, 不再无限重试烧额度;
                # 人话报告不冒充成功(无人值守项5)
                from ..harness.unattended import repair_decision
                _dec = repair_decision(2)
                recorder("run.repair_retry", {"action": "still_failed",
                                              "decision": _dec["action"]})
                result = {**result, "repair_flag": _dec["flag"],
                          "repair_message": _dec["message"]}
        # 无人值守硬门: 数据保护 + 回复数字一致性(全自动, 违规降 unverified)
        try:
            from ..harness.unattended import (check_data_protection,
                                              check_reply_numbers)
            _viol = check_data_protection(
                _data_before, snapshot_data_files(workspace), goal)
            if _viol:
                result = {**result, "data_protection_violations": _viol}
                recorder("run.data_protection", {"violations": _viol})
            _texts = []
            for _art in result.get("artifacts") or []:
                _fp = os.path.join(workspace, _art)
                if os.path.isfile(_fp) and os.path.getsize(_fp) < 262144:
                    _texts.append(open(_fp, encoding="utf-8",
                                       errors="ignore").read())
            _bad = check_reply_numbers(str(result.get("reply") or ""),
                                       _texts, goal)
            if _bad:
                result = {**result, "reply_number_mismatches": _bad}
                recorder("run.number_consistency", {"mismatches": _bad})
        except Exception:
            pass  # 硬门自身故障不拖垮任务, 但违规已记录时不放行(见 _finish)
        if not freeze_memory and result.get("model_calls"):
            # 模型真应答了才算注入发生: 试用额度/效用统计只记真曝光
            for item in retrieval.get("injected") or []:
                self.memory.bump_usage(item["id"])
            for item in retrieval.get("graph_expanded") or []:
                if item.get("memory_id"):
                    self.memory.bump_usage(item["memory_id"])
        return await self._finish(rid, goal, result, acceptance, workspace, retrieval, learn,
                                  recorder, started, path, task_type=task_type or "",
                                  freeze_memory=freeze_memory, retrieval_ms=retrieval_ms,
                                  emit_ui=emit_ui)

    async def resume(self, run_id: str, answer: str, confirm_fn=None) -> dict:
        """RUN-007: 回答挂起的问题, 从保存的消息快照继续。"""
        self.require_provider()
        snap_path = self._snapshot_path(run_id)
        if not os.path.isfile(snap_path):
            raise errors.RUN_INTERRUPTED(f"没有可恢复的快照: {run_id}")
        with open(snap_path, encoding="utf-8") as f:
            snap = json.load(f)
        run = self.runs.get(run_id)
        if not run or run["status"] != RunStatus.WAITING_USER.value:
            raise errors.RUN_ILLEGAL_TRANSITION("只有 waiting_user 状态的运行可以恢复")
        self.runs.set_status(run_id, RunStatus.RUNNING.value)
        started = time.monotonic()
        recorder = RunRecorder(self, run_id)
        recorder("run.owner", {"pid": os.getpid(), "host": socket.gethostname()})
        workspace = snap["workspace"]
        registry = self._registry(workspace)
        orchestrator = Orchestrator(self.cfg, self.provider_factory(self.cfg.executor()),
                                    registry, self._policy(registry, workspace),
                                    on_event=recorder, confirm_fn=confirm_fn)

        def save(messages: list[dict]) -> None:
            # 快照原子写走 fsutil(唯一 tmp + Windows 锁重试); 写失败不拖垮
            # 整个 run —— 快照是恢复辅助, 不是任务本身
            try:
                atomic_write_text(snap_path, json.dumps(
                    {**snap, "messages": messages},
                    ensure_ascii=False))
            except OSError:
                pass

        orchestrator.on_messages = save
        try:
            result = await orchestrator.resume(snap["messages"], answer,
                                               cancel_check=lambda: self._cancel_flags.get(run_id, False),
                                               confirm_fn=confirm_fn)
        except errors.HarnessError as e:
            recorder("run.failed", {"code": e.code, "message_safe": e.message_safe})
            result = {"status": "error", "reply": f"运行失败: {e.message_safe}", "error_code": e.code,
                      "artifacts": [], "turns": 0, "tool_calls": 0, "model_calls": 0}
        retrieval = {"injected": [{"id": i} for i in snap.get("memory_injected", [])]}
        return await self._finish(run_id, snap["goal"], result, snap.get("acceptance") or {},
                                  workspace, retrieval, snap.get("learn", False), recorder,
                                  started, snap_path, task_type=snap.get("task_type", ""))

    async def _finish(self, rid, goal, result, acceptance, workspace, retrieval, learn,
                      recorder, started, snapshot_path, task_type: str = "",
                      freeze_memory: bool = False, retrieval_ms: int = 0,
                      emit_ui=None) -> dict:
        latency = int((time.monotonic() - started) * 1000)
        if emit_ui is not None:
            emit_ui("phase.checking", {})
        evaluation = AcceptanceCriteria(acceptance).evaluate(result, workspace)
        evaluation["latency_ms"] = latency
        if result.get("data_protection_violations") or result.get(
                "reply_number_mismatches"):
            # 无人值守硬门违规: 验收再过也降 unverified, 不冒充成功
            evaluation = {**evaluation, "outcome": "unverified",
                          "passed": False,
                          "unattended_gate": {
                              "data_protection": result.get(
                                  "data_protection_violations") or [],
                              "number_mismatches": result.get(
                                  "reply_number_mismatches") or []}}
        if (result["status"] == "error" and evaluation.get("passed")
                and evaluation.get("checks")):
            # 终态已确定性验收通过, 只是收尾模型调用失败(限流/空回答):
            # 任务实际完成, 显示 error 是误导(2026-12-29 实测 calc 修复
            # 验收过却状态 error)。以终态为准, 错误码保留供诊断。
            result = {**result, "status": "done",
                      "reply": (result.get("reply") or
                                "任务已完成并通过验收(收尾时模型限流, 不影响结果)。")}
        self.evaluations.record(rid, "deterministic", acceptance, evaluation)
        run_status, reason = STATUS_TO_RUN[result["status"]]
        self.runs.set_status(rid, run_status.value, f"{reason}; acceptance={evaluation['outcome']}")
        passed = evaluation["passed"]
        if result["status"] == "error":
            # 基础设施/模型无回答导致的失败不是记忆的回归证据
            # (2026-12-29 实测: 两次模型无回答把无关记忆回滚掉):
            # 验收照常记录, 但不奖惩被注入记忆。
            passed = None
        injected_ids = [i["id"] for i in retrieval.get("injected", [])]
        graph_ids = [i["memory_id"] for i in
                     retrieval.get("graph_expanded") or []
                     if i.get("memory_id") not in injected_ids]
        injected_ids = injected_ids + graph_ids
        contract_actions = []
        if not freeze_memory:  # benchmark 冻结: 不计数、不处置, 记忆状态保持实验开始时原样
            # 信用分配核对(2026-12-31 学错实测): 注入了但模型没照做、
            # 任务靠显式指令通过时, 旧行为仍记 verified, 错惯例 3 轮
            # 晋升。带合同验收条款(output_contains/regex)的记忆, 条款
            # 未在回复/产物中满足就不记成功(也不记回归: 没照做不是
            # 照做后失败)。任务失败照常记回归。
            haystack = None
            for item_id in injected_ids:
                item_passed = passed
                if passed is True:
                    item = self.memory.get(item_id) or {}
                    clauses = ((item.get("content") or {})
                               .get("contract_clauses") or {})
                    checks = [c for c in clauses.get("acceptance") or []
                              if c.get("kind") in ("output_contains",
                                                   "output_regex")]
                    if checks:
                        if haystack is None:
                            # 有产物只看产物: 回复会提及被纠正掉的标记
                            # (实测: 模型照做后自纠删除【错】, 回复里
                            # 提到该词, 误判照做)。无产物才看回复。
                            haystack = ""
                            for art in result.get("artifacts") or []:
                                try:
                                    fp = os.path.join(workspace, art)
                                    if os.path.isfile(fp) and os.path.getsize(fp) < 262144:
                                        haystack += "\n" + open(
                                            fp, encoding="utf-8",
                                            errors="ignore").read()
                                except OSError:
                                    pass
                            if not haystack:
                                haystack = str(result.get("reply") or "")
                        import re as _re
                        def _ok(c):
                            if c["kind"] == "output_contains":
                                return str(c.get("text") or "") in haystack
                            try:
                                return bool(_re.search(
                                    str(c.get("pattern") or ""), haystack))
                            except _re.error:
                                return True
                        if not all(_ok(c) for c in checks):
                            item_passed = None
                            # 照错后自纠/未照做: 隔离回归候选(Quick 项4)
                            try:
                                from ..learning.self_correction import (
                                    record_self_correction)
                                record_self_correction(
                                    self.data_dir, run_id=rid,
                                    memory_ids=[item_id],
                                    kind="clause_not_followed_passed",
                                    detail="contract clause not in artifact")
                            except Exception:
                                pass
                if item_passed is not None:
                    self.memory.record_outcome(item_id, item_passed is True)
                contract_actions += self.governance.lifecycle_after_outcome(
                    [item_id], item_passed, run_id=rid)
        if contract_actions:
            recorder("contract.lifecycle", {"actions": contract_actions})
        self.db.execute(
            "INSERT INTO experiences(id, run_id, summary, outcome, scope_json, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (new_id("exp"), rid, goal[:200], evaluation["outcome"],
             json.dumps({"status": result["status"]}, ensure_ascii=False), utc_now()))
        recorder("evaluation.completed", {"outcome": evaluation["outcome"],
                                          "checks": evaluation["checks"], "latency_ms": latency})
        if emit_ui is not None and result["status"] in ("done", "waiting_user"):
            # 回复先行(2026-12-21): 检查已完成, 反思是额外模型调用, 不该挡回复。
            # 最终 done 仍以完整 out 为准(学习结果/耗时后补), 这里只是先展示。
            emit_ui("reply.ready", {
                "reply": result.get("reply", ""), "question": result.get("question", ""),
                "status": result["status"], "passed": passed,
                "artifacts": result.get("artifacts", []),
                "will_reflect": bool(learn)})
        reflection = {"triggered": False, "reason": "reflection_disabled",
                      "reason_label": reflection_reason_label("reflection_disabled")}
        reflection_started = time.monotonic()
        if learn and result["status"] != "waiting_user":
            reflection = await self.reflect_run(rid, goal, result, evaluation, recorder, workspace,
                                                task_type)
        reflection_ms = int((time.monotonic() - reflection_started) * 1000)
        if not freeze_memory:
            try:
                self.graph.sync_from_db()  # 新运行/新记忆进经验图(D)
            except Exception:
                pass
        total_ms = int((time.monotonic() - started) * 1000)
        # 环节耗时进日志(0.15.2): 简单任务慢在哪一步, 一眼能定位
        try:
            from ..core.logsys import log_event
            log_event("system", "INFO",
                      f"任务耗时 总{total_ms}ms 找经验{retrieval_ms}ms "
                      f"执行{latency}ms 总结经验{reflection_ms}ms "
                      f"模型调用{result.get('model_calls', 0)}次 "
                      f"工具{result.get('tool_calls', 0)}次",
                      context={"run_id": rid, "total_ms": total_ms,
                               "retrieval_ms": retrieval_ms, "execution_ms": latency,
                               "reflection_ms": reflection_ms})
        except Exception:
            pass
        if result["status"] != "waiting_user":
            try:
                os.remove(snapshot_path)
            except OSError:
                pass
        skipped = {}  # 为什么没注入 —— 静默跳过会让人以为学习没生效
        for s in retrieval.get("skipped") or []:
            skipped[s.get("reason", "?")] = skipped.get(s.get("reason", "?"), 0) + 1
        # R6 零工具防御的标记透传到最终输出(诊断可见)
        guard = {k: result[k] for k in ("zero_tool_recovered", "zero_tool_flag",
                                        "parse_degraded", "repair_recovered", "repair_flag",
                                        "data_protection_violations",
                                        "reply_number_mismatches")
                 if k in result}
        return {"run_id": rid, "status": result["status"], "error_code": result.get("error_code", ""),
                "reply": result.get("reply", ""), "question": result.get("question", ""),
                "artifacts": result.get("artifacts", []), "turns": result.get("turns", 0),
                "tool_calls": result.get("tool_calls", 0),
                "tools_used": result.get("tools_used", []),
                "tools_succeeded": result.get("tools_succeeded", []),
                "usage_total": getattr(recorder, "usage_total", {}),
                "model_calls": result.get("model_calls", 0),
                "channel": result.get("channel", ""),
                "outcome": evaluation["outcome"], "passed": passed, "checks": evaluation["checks"],
                "latency_ms": latency,
                "timing_ms": {"retrieval_ms": retrieval_ms, "execution_ms": latency,
                              "reflection_ms": reflection_ms, "total_ms": total_ms},
                "memory_injected": [i["id"] for i in retrieval.get("injected", [])],
                "graph_injected": graph_ids,
                "memory_skipped": skipped, "reflection": reflection,
                "contract_actions": contract_actions, **guard}

    # ── 反思 → 提案 ──
    async def reflect_run(self, rid, goal, result, evaluation, recorder, workspace,
                          task_type: str = "") -> dict:
        should, reason = should_reflect(result, evaluation, True, self.cfg.reflection_max_calls,
                                       learning_mode=self.cfg.learning_mode,
                                       goal=goal)
        if not should:
            recorder("reflection.skipped", {"reason": reason})
            try:
                from ..core.logsys import log_event
                log_event("learning", "INFO",
                          f"反思未触发: {reflection_reason_label(reason)}",
                          code=reason)
            except Exception:
                pass
            return {"triggered": False, "reason": reason,
                    "reason_label": reflection_reason_label(reason)}
        recorder("reflection.queued", {"reason": reason})
        trajectory, _refs = build_trajectory(self.events.timeline(rid, limit=2000),
                                             self.tool_calls.list_for_run(rid), goal, result,
                                             evaluation, task_type)
        refs = valid_ref_set(trajectory)
        _refl_provider = self.reflector_factory(self.cfg.reflector())
        if hasattr(_refl_provider, "on_switch"):
            _refl_provider.on_switch = (
                lambda frm, to, code: recorder(
                    "model.failover",
                    {"from": frm, "to": to, "code": code,
                     "phase": "reflection"}))
        reflector = Reflector(_refl_provider,
                              max_calls=self.cfg.reflection_max_calls, valid_refs=refs)
        reflection = await reflector.reflect(trajectory)
        summary = {"triggered": True, "reason": reason,
                   "reason_label": reflection_reason_label(reason),
                   "learning_value": reflection.get("learning_value", "none"),
                   "error": reflection.get("error", ""), "proposals": []}
        if reflection.get("error"):
            recorder("reflection.completed", {**summary, "proposals": []})
            return summary
        service = ProposalService(
            self.proposals, self.memory, valid_refs=refs,
            registered_tools=self._registry(workspace).names(),
            learning_mode=self.cfg.learning_mode, governance=self.governance,
            contract_cfg={k: getattr(self.cfg, k) for k in
                          ("contract_trial_max_injections", "contract_trial_ttl_days",
                           "contract_promote_verified", "contract_rollback_regressions")})
        outcomes = service.submit(
            reflection, rid,
            context={"passed": evaluation.get("passed"),
                     "outcome": evaluation.get("outcome"),
                     "task_type": task_type or "", "goal": goal,
                     "namespace": getattr(self.cfg, "memory_namespace", "default")})
        for o in outcomes:
            recorder("proposal.created",
                     {k: v for k, v in o.items() if k not in ("problems", "decision")})
        summary["proposals"] = outcomes
        recorder("reflection.completed",
                 {"learning_value": summary["learning_value"],
                  "n_proposals": len(outcomes),
                  "pending_review": sum(1 for o in outcomes if o["status"] == "pending_review"),
                  "auto_published_trial": sum(1 for o in outcomes if o["status"] == "monitored"),
                  "auto_rejected": sum(1 for o in outcomes if o["status"] == "rejected")})
        return summary


    # ── 0.14.0 会话内核: 多轮聊天 + 学习融合 ──
    def _session_context(self, session_id: str) -> list[dict]:
        """把会话历史变成模型上下文。太长时压缩: 旧轮次摘要 + 最近 6 条原文,
        关键约定(用户纠正/惯例)保留在摘要里不丢。"""
        sess = self.sessions.get(session_id) or {}
        msgs = self.sessions.messages(session_id, limit=100)
        history = [{"role": m["role"], "content": m["content"]}
                   for m in msgs if m["role"] in ("user", "assistant")]
        total = sum(len(m["content"]) for m in history)
        if len(history) > 12 or total > 12000:
            old, recent = history[:-6], history[-6:]
            lines = []
            for m in old:
                who = "用户" if m["role"] == "user" else "助手"
                lines.append(f"{who}: {m['content'][:200]}")
            summary = "【之前聊过】\n" + "\n".join(lines[:10] + (["…"] if len(lines) > 20 else []) + lines[-10:])
            self.sessions.set_summary(session_id, summary)
            return [{"role": "user", "content": summary}] + recent
        out = []
        if sess.get("summary"):
            out.append({"role": "user", "content": sess["summary"]})
        return out + history

    async def chat_turn(self, session_id: str, text: str, check_text: str | None = None,
                        learn: bool | None = None, use_memory: bool = True,
                        confirm_fn=None, event_sink=None) -> dict:
        """一轮聊天: 带历史上下文执行(可用文件/命令工具), 轨迹进学习合同。
        每轮自动注入相关记忆; 验收通过才 verified_success 学习, 失败转考题。"""
        from ..evaluation.plain_check import infer_task_type, parse_check_text
        from ..core.logsys import log_event
        sess = self.sessions.get(session_id)
        if sess is None:
            raise errors.HarnessError("这个对话不存在, 可能已被删除。")
        history = self._session_context(session_id)
        self.sessions.add_message(session_id, "user", text,
                                  meta={"check_text": check_text or ""})
        parsed = parse_check_text(check_text, goal=text)
        acceptance = parsed["acceptance"]
        log_event("ui", "INFO", "收到聊天消息", context={
            "session": session_id, "chars": len(text), "history": len(history),
            "checks": len(acceptance)})
        out = await self.execute(
            text, acceptance, infer_task_type(text), use_memory=use_memory,
            learn=learn, confirm_fn=confirm_fn, extra_messages=history,
            event_sink=event_sink,
            on_run_started=lambda rid: self._session_runs.__setitem__(session_id, rid))
        self._session_runs.pop(session_id, None)
        # 它用到了学到的东西: 记忆标题人话列表(界面可折叠显示)
        used = []
        _titles = None
        for mid in (out.get("memory_injected") or []) + \
                (out.get("graph_injected") or []):
            item = self.memory.get(mid) if hasattr(self.memory, "get") else None
            if item:
                used.append({"id": mid, "title": item.get("title", "")})
            else:
                if _titles is None:
                    _titles = {m["id"]: m.get("title", "")
                               for m in self.memory.list_items()}
                if mid in _titles:
                    used.append({"id": mid, "title": _titles[mid]})
        out = {**out, "session_id": session_id, "memory_used": used,
               "check_understood": parsed["understood"],
               "check_undecidable": parsed["undecidable"],
               "check_state": parsed.get("state", ""),
               "check_hint": parsed.get("hint", "")}
        reply = out.get("reply") or out.get("question") or ""
        self.sessions.add_message(session_id, "assistant", reply, run_id=out.get("run_id", ""),
                                  meta={"passed": out.get("passed"),
                                        "check_state": parsed.get("state", ""),
                                        "check_hint": parsed.get("hint", ""),
                                        "timing_ms": out.get("timing_ms", {}),
                                        "memory_used": [u["title"] for u in used],
                                        "tools_used": out.get("tools_used", []),
                                        "artifacts": out.get("artifacts", []),
                                        "reflection": out.get("reflection", {})})
        # 失败转考题(沿用 exam 机制): 有检查标准且没通过时自动生成
        if acceptance and out.get("passed") is False and out.get("run_id"):
            try:
                bundle = self.make_run_bundle(out["run_id"])
                exam = self.exam_store().add_failure(bundle)
                out["exam_id"] = exam.get("task_id", "") if isinstance(exam, dict) else ""
                log_event("learning", "INFO", "这次没做对, 已转成考题下次自查",
                          context={"session": session_id})
            except Exception as exc:
                log_event("learning", "WARN", f"失败转考题没成功: {exc}",
                          code="EXAM_FROM_RUN_FAILED")
        return out

    def stop_session(self, session_id: str) -> bool:
        rid = self._session_runs.get(session_id)
        return self.cancel(rid) if rid else False

    # ── 崩溃恢复(RUN-008): 只标记, 绝不重放 ──
    def recover(self) -> dict:
        host = socket.gethostname()
        recovered = []
        for run in self.runs.list(limit=1000, status=RunStatus.RUNNING.value):
            owner = None
            for ev in self.events.timeline(run["id"], limit=5000):
                if ev["event_type"] == "run.owner":
                    owner = ev["payload"]
            if owner and owner.get("host") != host:
                continue  # 别的机器上的运行, 无法判断
            if owner and owner.get("pid") and owner["pid"] != os.getpid() \
                    and pid_alive(int(owner["pid"])):
                continue  # 仍在另一个进程里运行
            uncertain = self.tool_calls.mark_in_flight_uncertain(run["id"])
            self.events.append(run["id"], "run.interrupted",
                               {"reason": "owning process is gone; in-flight tool calls marked uncertain; "
                                          "nothing is replayed", "uncertain_calls": uncertain})
            self.runs.set_status(run["id"], RunStatus.INTERRUPTED.value, "interrupted_by_restart")
            recovered.append({"run_id": run["id"], "uncertain_tool_calls": uncertain})
        return {"recovered": recovered}

    def cancel(self, run_id: str) -> bool:
        self._cancel_flags[run_id] = True
        return True

    # ── 数据管理 ──
    def backup(self) -> dict:
        return BackupManager(self.db, os.path.join(self.data_dir, "backups")).backup()

    def restore(self, path: str) -> dict:
        return BackupManager(self.db, os.path.join(self.data_dir, "backups")).restore(path)

    def export(self, run_id: str | None = None, output_dir: str | None = None) -> dict:
        out = output_dir or os.path.join(self.data_dir, "exports", time.strftime("%Y%m%d-%H%M%S"))
        return DataExporter(self.db).export_all(run_id, out)

    def replay(self, run_id: str) -> dict:
        return TrajectoryReplay(self.db).replay(run_id)

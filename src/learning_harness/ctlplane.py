# -*- coding: utf-8 -*-
"""ctlplane — ctlplane v0.2 协议适配层(standard 档 + 已实现能力)。

lh 原有 ctl 是文件队列 CLI(借 freehand-rs 思想), 不是 HTTP daemon:
无 token/discovery/heartbeat, 状态词与退出码也与 ctlplane 不同。
本模块在 ControlQueue 之上加一层纯标准库 HTTP 适配, 不改 ctl 旧契约:

- 选档 standard(core + 版本协商 + 错误码表 + 0.1 形态兼容);
  另实现并广告 idempotency.key / tasks.groups / artifacts.declare /
  budgets.quota(token) / events.sse / heartbeat.lease /
  capabilities.negotiate / auth.scopes / tasks.parallel。不广告
  sessions(ctl worker 无会话上下文, 不冒充)。
- 并行执行: dispatcher 按 max_concurrency(默认 3, 1=串行兼容旧行为)
  拉 worker; capabilities 广告 tasks.parallel, heartbeat 报
  max_concurrency/running_count。queue_pos 为 FIFO 序位(非等待估计)。
- 权限三档(spec §4.1): read 只读 / submit 派活+取消自己任务 /
  admin 全部含 shutdown; 每启动三把 token 各自再生, discovery
  文件 0o600, 越权 403 E_FORBIDDEN。
- 状态映射: interrupted→failed+interrupted:true, waiting_user→failed,
  墙钟超限→timeout(适配层监控杀树, 不等 worker 自觉)。
- 退出码映射(spec §11)只用于 ctlplane 客户端命令, 与旧 ctl 退出码并存:
  0 成功, 1 任务失败/取消/超时, 2 daemon 不可达, 3 wait 超时, 4 用法/未知任务。
- 事件: lh.event/1 已脱敏, 适配层再 redact 一遍, seq 从 0 单调,
  ts 转 epoch_ms; 首条合成 task_submitted, 终态合成 task_end。
边界: cost_usd_cap>0 无定价来源只记录不强制(见 implementation-status);
token 预算靠事件流 in_tok/out_tok 累计强制, 精度以事件为准。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__
from .control import ControlError, ControlQueue
from .core.fsutil import atomic_write_text
from .core.logsys import redact

PROTOCOL_VERSION = "0.2"
TOKEN_HEADER = "X-Ctlplane-Token"
CAPABILITIES = [
    "events.since", "events.jsonl", "cancel.immediate", "cancel.tree-kill",
    "sandbox.workdir", "reconciliation", "capabilities.negotiate",
    "idempotency.key", "tasks.groups", "artifacts.declare",
    "budgets.quota", "heartbeat.lease", "events.sse",
    "auth.scopes", "tasks.parallel",
]
# spec §4.1 scope 集; 三档 token 各持子集(admin 持全集)
SCOPE_TIERS = {
    "read": frozenset({"task.read", "events.read"}),
    "submit": frozenset({"task.read", "events.read",
                         "task.submit", "task.cancel"}),
    "admin": frozenset({"task.read", "events.read", "task.submit",
                        "task.cancel", "config.read", "config.write",
                        "shutdown"}),
}
DEFAULT_MAX_CONCURRENCY = 3
# spec §12.1 稳定错误码表
ERROR_CODES = {
    400: "E_VALIDATION", 401: "E_AUTH", 403: "E_FORBIDDEN",
    404: "E_NOT_FOUND", 409: "E_CONFLICT", 503: "E_UNAVAILABLE",
    500: "E_INTERNAL",
}
TERMINAL_STATES = ("done", "failed", "cancelled", "timeout")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_IDEM_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")

# spec §11 客户端退出码(与旧 ctl 退出码不同, 只用于 ctlplane 子命令)
CP_EXIT_OK = 0
CP_EXIT_TASK_FAILED = 1
CP_EXIT_UNREACHABLE = 2
CP_EXIT_WAIT_TIMEOUT = 3
CP_EXIT_USAGE = 4


def ctlplane_exit_code(state: str) -> int:
    return CP_EXIT_OK if state == "done" else CP_EXIT_TASK_FAILED


def _now_ms() -> int:
    return int(time.time() * 1000)


def _iso_to_ms(value: str) -> int:
    try:
        return int(datetime.fromisoformat(
            str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except (ValueError, OverflowError):
        return _now_ms()


class CtlplaneAdapter:
    """ControlQueue → ctlplane 语义。meta 侧车存协议字段与状态覆盖。"""

    def __init__(self, data_dir, *, workspace: str = "",
                 config_path: str = "", spawn: bool = True,
                 max_concurrency: int = DEFAULT_MAX_CONCURRENCY):
        self.queue = ControlQueue(data_dir)
        self.data_dir = Path(data_dir)
        self.workspace = workspace
        self.config_path = config_path
        self.spawn = spawn
        self.max_concurrency = max(1, min(16, int(max_concurrency or 1)))
        self.meta_path = self.data_dir / "ctlplane-meta.json"
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self.reconciled = {"queued": 0, "running": 0}
        for t in self.queue._load():
            if t.get("status") in self.reconciled:
                self.reconciled[t["status"]] += 1
        self.queue.reconcile()
        self._dispatcher = None
        if spawn:
            self._dispatcher = threading.Thread(
                target=self._dispatch_loop, daemon=True,
                name="ctlplane-dispatcher")
            self._dispatcher.start()

    # ── meta 存储 ──
    def _meta(self) -> dict:
        try:
            raw = json.loads(self.meta_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw.setdefault("tasks", {})
                raw.setdefault("idem", {})
                return raw
        except (OSError, ValueError):
            pass
        return {"tasks": {}, "idem": {}}

    def _save_meta(self, meta: dict) -> None:
        atomic_write_text(self.meta_path, json.dumps(
            meta, ensure_ascii=False, indent=1))

    def _task_meta(self, task_id: str) -> dict:
        return dict(self._meta()["tasks"].get(task_id) or {})

    def _set_meta(self, task_id: str, **fields) -> dict:
        with self._lock:
            meta = self._meta()
            cur = dict(meta["tasks"].get(task_id) or {})
            cur.update(fields)
            meta["tasks"][task_id] = cur
            self._save_meta(meta)
            return cur

    # ── 状态映射 ──
    def state_of(self, task: dict) -> str:
        override = self._task_meta(task["id"]).get("state_override")
        if override:
            return str(override)
        status = str(task.get("status") or "")
        return {"queued": "queued", "running": "running", "done": "done",
                "failed": "failed", "cancelled": "cancelled",
                "interrupted": "failed", "waiting_user": "failed",
                }.get(status, "failed")

    def status(self, task: dict) -> dict:
        meta = self._task_meta(task["id"])
        state = self.state_of(task)
        terminal = state in TERMINAL_STATES
        events = self.queue.events(task["id"], limit=500)
        last = events[-1] if events else {}
        result = self.queue.result(task["id"]) or {}
        out = {
            "task_id": task["id"], "state": state, "terminal": terminal,
            "phase": last.get("phase") or state,
            "workdir": task.get("workspace") or self.workspace,
            "max_seconds": int(meta.get("max_seconds")
                               or task.get("timeout_s") or 0),
            "cancel_requested": bool(meta.get("cancel_requested")),
            "interrupted": task.get("status") == "interrupted",
        }
        started = task.get("started_at") or task.get("created_at")
        if started and out["max_seconds"]:
            out["deadline_ms"] = (_iso_to_ms(started)
                                  + out["max_seconds"] * 1000)
        if last.get("ts"):
            out["event_age_ms"] = max(0, _now_ms() - _iso_to_ms(last["ts"]))
        if result.get("channel"):
            out["provider"] = result["channel"]
        for key in ("session_id", "task_group_id", "idempotency_key"):
            if meta.get(key):
                out[key] = meta[key]
        if meta.get("expected_artifacts") is not None:
            out["artifacts"] = (self._artifacts(task, meta)
                                if terminal else [])
        if meta.get("budget") is not None or meta.get("max_seconds"):
            out["budget_status"] = self._budget_status(task, meta)
        if terminal:
            exit_obj = {"status": state}
            reply = str(result.get("reply") or result.get("summary") or "")
            if reply:
                exit_obj["reply_short"] = redact(reply)[:500]
            if meta.get("budget_exceeded"):
                exit_obj["budget_exceeded"] = meta["budget_exceeded"]
            out["exit"] = exit_obj
            err = (meta.get("error") or task.get("note")
                   or result.get("error") or "")
            if err and state != "done":
                out["error"] = redact(str(err))[:500]
        return out

    def _budget_status(self, task: dict, meta: dict) -> dict:
        budget = meta.get("budget") or {}
        started = task.get("started_at") or task.get("created_at")
        elapsed = (max(0, _now_ms() - _iso_to_ms(started)) // 1000
                   if started else 0)
        out = {"max_seconds": int(meta.get("max_seconds") or 0),
               "elapsed_seconds": int(elapsed),
               "tokens_used": self._tokens_used(task["id"])}
        if budget.get("token_budget") is not None:
            out["token_budget"] = int(budget["token_budget"])
        if budget.get("cost_usd_cap") is not None:
            out["cost_usd_cap"] = budget["cost_usd_cap"]
        return out

    def _tokens_used(self, task_id: str) -> int:
        total = 0
        for ev in self.queue.events(task_id, limit=1000):
            data = ev.get("data") or {}
            for key in ("in_tok", "out_tok", "input_tokens",
                        "output_tokens", "prompt_tokens",
                        "completion_tokens"):
                val = data.get(key)
                if isinstance(val, (int, float)):
                    total += int(val)
        return total

    def _artifacts(self, task: dict, meta: dict) -> list[dict]:
        base = Path(task.get("workspace") or self.workspace or ".")
        out = []
        for rel in meta.get("expected_artifacts") or []:
            path = (base / str(rel)).resolve()
            try:
                path.relative_to(base.resolve())
            except ValueError:
                continue                    # 路径越界不报告
            if path.is_file():
                data = path.read_bytes()
                out.append({"name": str(rel), "path": str(rel),
                            "size": len(data),
                            "sha256": hashlib.sha256(data).hexdigest(),
                            "produced_ms": int(path.stat().st_mtime * 1000)})
        return out

    # ── 提交 / 取消 ──
    def submit(self, body: dict, owner_id: str = "") -> tuple[int, dict]:
        if not isinstance(body, dict):
            return 400, _err("请求体必须是 JSON 对象")
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            return 400, _err("prompt 不能为空")
        workdir = str(body.get("workdir") or self.workspace or "")
        if workdir and (not os.path.isabs(workdir)
                        or not Path(workdir).is_dir()):
            return 400, _err("workdir 必须是已存在的绝对路径")
        for field, pattern in (("session_id", _ID_RE),
                               ("task_group_id", _ID_RE),
                               ("idempotency_key", _IDEM_RE)):
            val = body.get(field)
            if val is not None and not pattern.match(str(val)):
                return 400, _err(f"{field} 格式不对")
        budget = body.get("budget") or {}
        if not isinstance(budget, dict):
            return 400, _err("budget 必须是对象")
        max_seconds = budget.get("max_seconds", body.get("max_seconds"))
        try:
            max_seconds = int(max_seconds) if max_seconds is not None else 0
            token_budget = (int(budget["token_budget"])
                            if budget.get("token_budget") is not None
                            else None)
        except (TypeError, ValueError):
            return 400, _err("budget 数字字段格式不对")
        if max_seconds < 0 or (token_budget is not None
                               and token_budget < 0):
            return 400, _err("budget 不能为负")
        expected = body.get("expected_artifacts")
        if expected is not None and not (
                isinstance(expected, list)
                and all(isinstance(x, str) for x in expected)):
            return 400, _err("expected_artifacts 必须是字符串数组")

        idem = body.get("idempotency_key")
        with self._lock:
            if idem:
                existing = self._meta()["idem"].get(str(idem))
                if existing:
                    try:
                        task = self.queue.get(existing)
                        return 200, self.status(task)
                    except ControlError:
                        pass
            queue_pos = 1 + sum(
                1 for t in self.queue._load()
                if t.get("status") in ("queued", "running")
                and self.state_of(t) not in TERMINAL_STATES)
            task = self.queue.submit(
                prompt, workspace=workdir,
                timeout_s=max_seconds or 900, spawn=False,
                config_path=self.config_path)
            meta_fields = {
                "max_seconds": max_seconds, "budget": budget or None,
                "session_id": body.get("session_id"),
                "task_group_id": body.get("task_group_id"),
                "idempotency_key": idem,
                "expected_artifacts": expected,
                "owner_id": owner_id or None,
                "submitted_ms": _now_ms(),
            }
            meta = self._meta()
            meta["tasks"][task["id"]] = {
                k: v for k, v in meta_fields.items() if v is not None}
            if idem:
                meta["idem"][str(idem)] = task["id"]
            self._save_meta(meta)
            if token_budget == 0:
                # 额度为零: 不拉 worker, 直接 failed+budget_exceeded(§9)
                self.queue.finish(task["id"], "failed", {
                    "error_code": "BUDGET_EXCEEDED",
                    "error": "token_budget=0"})
                self._set_meta(task["id"], state_override="failed",
                               budget_exceeded={"kind": "token"})
        receipt = {"task_id": task["id"], "state": "queued",
                   "queue_pos": queue_pos, "workdir": workdir,
                   "max_seconds": max_seconds}
        for key in ("session_id", "task_group_id", "idempotency_key"):
            if body.get(key):
                receipt[key] = body[key]
        return 200, receipt

    def cancel(self, task_id: str, owner_id: str = "",
               is_admin: bool = True) -> tuple[int, dict]:
        try:
            task = self.queue.get(task_id)
        except ControlError:
            return 404, _err(f"未知任务: {task_id}", 404)
        if not is_admin and self._task_meta(task_id).get(
                "owner_id") != owner_id:
            # submit 档只能取消自己派的任务(owner=token 指纹)
            return 403, _err("无权取消他人任务", 403)
        if self.state_of(task) in TERMINAL_STATES:
            return 200, self.status(task)   # 幂等: 终态返回现状
        self._set_meta(task_id, cancel_requested=True)
        task = self.queue.cancel(task_id)
        return 200, self.status(task)

    def events(self, task_id: str, since: int = 0) -> tuple[int, dict]:
        try:
            task = self.queue.get(task_id)
        except ControlError:
            return 404, _err(f"未知任务: {task_id}", 404)
        meta = self._task_meta(task_id)
        lines = [{"seq": 0, "ts": int(meta.get("submitted_ms")
                                      or _now_ms()),
                  "type": "task_submitted", "data": {}}]
        for ev in self.queue.events(task_id, limit=1000):
            data = dict(ev.get("data") or {})
            data["lh_type"] = ev.get("type")
            if ev.get("summary"):
                data["summary"] = redact(str(ev["summary"]))[:200]
            lines.append({
                "seq": int(ev.get("seq") or len(lines)),
                "ts": _iso_to_ms(ev.get("ts") or ""),
                "type": _event_type(str(ev.get("type") or "")),
                "data": _redact_obj(data)})
        state = self.state_of(task)
        if state in TERMINAL_STATES:
            lines.append({"seq": max(e["seq"] for e in lines) + 1,
                          "ts": _iso_to_ms(task.get("finished_at") or ""),
                          "type": "task_end",
                          "data": {"final_state": state}})
        lines.sort(key=lambda e: e["seq"])
        picked = [e for e in lines if e["seq"] >= since]
        return 200, {"task_id": task_id, "state": state,
                     "count": len(picked),
                     "events": "\n".join(
                         json.dumps(e, ensure_ascii=False)
                         for e in picked)}

    def group(self, group_id: str) -> tuple[int, dict]:
        meta = self._meta()["tasks"]
        members = [tid for tid, m in meta.items()
                   if m.get("task_group_id") == group_id]
        if not members:
            return 404, _err(f"未知任务组: {group_id}", 404)
        states = {s: 0 for s in ("queued", "running") + TERMINAL_STATES}
        for tid in members:
            try:
                states[self.state_of(self.queue.get(tid))] += 1
            except ControlError:
                continue
        return 200, {"group_id": group_id, "count": len(members),
                     "states": states, "tasks": members}

    # ── 并行调度(max_concurrency 工位) + 预算/墙钟监控 ──
    def _dispatch_loop(self) -> None:
        while not self._stop.wait(0.2):
            try:
                self._dispatch_once()
            except Exception:
                pass                        # 调度失败不杀 daemon

    def _dispatch_once(self) -> None:
        self.queue.reconcile()
        tasks = self.queue._load()
        running = 0
        for t in tasks:
            if self.state_of(t) in TERMINAL_STATES:
                continue
            meta = self._task_meta(t["id"])
            if self._enforce_budgets(t, meta):
                continue
            if t.get("status") == "running":
                running += 1
        slots = self.max_concurrency - running
        for t in tasks:                     # FIFO 补满空闲工位
            if slots <= 0:
                break
            if (t.get("status") == "queued"
                    and self.state_of(t) == "queued"):
                pid = self.queue._spawn_worker(t["id"])
                updated = self.queue._update_if(
                    t["id"], ("queued",), pid=pid, status="running",
                    started_at=datetime.now(timezone.utc).isoformat(
                        timespec="seconds"))
                if updated is None:
                    # 拉起途中被取消: worker 自查 cancelled 会退出,
                    # 再杀树兜底, 不占工位
                    from .control import kill_tree
                    kill_tree(pid)
                    continue
                slots -= 1

    def _enforce_budgets(self, task: dict, meta: dict) -> bool:
        """超限则杀树并写覆盖终态; 返回 True 表示已终结。"""
        if task.get("status") not in ("queued", "running"):
            return False
        max_seconds = int(meta.get("max_seconds") or 0)
        started = task.get("started_at") or task.get("created_at")
        if (max_seconds and started
                and _now_ms() - _iso_to_ms(started) > max_seconds * 1000):
            self.queue.cancel(task["id"])
            self._set_meta(task["id"], state_override="timeout",
                           error="墙钟预算超限")
            return True
        budget = meta.get("budget") or {}
        token_budget = budget.get("token_budget")
        if token_budget is not None and int(token_budget) > 0:
            if self._tokens_used(task["id"]) > int(token_budget):
                self.queue.cancel(task["id"])
                self._set_meta(task["id"], state_override="failed",
                               budget_exceeded={"kind": "token"},
                               error="token 预算超限")
                return True
        return False

    def shutdown_tasks(self) -> None:
        self._stop.set()
        for t in self.queue._load():
            if self.state_of(t) not in TERMINAL_STATES:
                try:
                    self.queue.cancel(t["id"])
                except ControlError:
                    pass


def _event_type(lh_type: str) -> str:
    return {"model.failover": "route_switch",
            "tool.proposed": "tool_call",
            "run.started": "turn_start"}.get(lh_type, lh_type or "event")


def _redact_obj(value):
    if isinstance(value, dict):
        return {k: ("***" if k.lower() in
                    ("api_key", "token", "secret", "password",
                     "authorization") else _redact_obj(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_obj(v) for v in value]
    if isinstance(value, str):
        return redact(value)[:300]
    return value


def _err(message: str, status: int = 400, code: str = "") -> dict:
    return {"error": message,
            "code": code or ERROR_CODES.get(status, "E_INTERNAL")}


def required_scope(method: str, path: str) -> str:
    """路径→所需 scope(spec §4.1); 未知路径按只读, 仍走 404。"""
    if method == "POST" and path == "/api/task":
        return "task.submit"
    if method == "DELETE" and path.startswith("/api/task/"):
        return "task.cancel"
    if method == "POST" and path == "/api/shutdown":
        return "shutdown"
    if path.startswith("/api/events/"):
        return "events.read"
    return "task.read"


def _owner_id(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


class CtlplaneServer:
    """loopback HTTP daemon + discovery 文档。token 每启动再生。"""

    def __init__(self, data_dir, *, workspace: str = "",
                 config_path: str = "", port: int = 0,
                 token: str = "", spawn: bool = True,
                 max_concurrency: int = DEFAULT_MAX_CONCURRENCY):
        self.adapter = CtlplaneAdapter(
            data_dir, workspace=workspace, config_path=config_path,
            spawn=spawn, max_concurrency=max_concurrency)
        self.data_dir = Path(data_dir)
        # 三档 token 每启动各自再生(192 bits); token 参数只作 admin
        # 兼容旧调用, self.token 恒为 admin 档
        self.tokens = {tier: secrets.token_hex(24)
                       for tier in ("read", "submit", "admin")}
        if token:
            self.tokens["admin"] = token
        self.token = self.tokens["admin"]
        self.started_ms = _now_ms()
        self.discovery_path = self.data_dir / "ctlplane-daemon.json"
        adapter = self.adapter
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):   # 机器面不刷人类日志
                pass

            def _send(self, status, obj):
                body = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check(self, query, method="GET", path="/"):
                """版本+认证+scope; 通过返回 (档位, owner指纹)。"""
                version = (self.headers.get("X-Ctlplane-Protocol-Version")
                           or (query.get("protocol_version") or [""])[0])
                if version and version.split(".")[0] != "0":
                    self._send(400, _err(
                        f"不支持的协议主版本: {version}", 400,
                        "E_VERSION_UNSUPPORTED"))
                    return None
                presented = (self.headers.get(TOKEN_HEADER)
                             or self.headers.get("X-Freehand-Token") or "")
                tier = None
                for name, value in server_ref.tokens.items():
                    if secrets.compare_digest(presented, value):
                        tier = name
                if tier is None:
                    self._send(401, _err("token 无效", 401))
                    return None
                if required_scope(method, path) not in SCOPE_TIERS[tier]:
                    self._send(403, _err(
                        f"{tier} 档无权 {method} {path}", 403))
                    return None
                return tier, _owner_id(presented)

            def _route(self, method):
                parsed = urlparse(self.path)
                query = parse_qs(parsed.query)
                path = parsed.path.rstrip("/") or "/"
                body = {}
                if method == "POST":
                    length = int(self.headers.get("Content-Length") or 0)
                    raw = self.rfile.read(length) if length else b""
                    if raw:
                        try:
                            body = json.loads(raw.decode("utf-8"))
                        except ValueError:
                            return self._send(400, _err("请求体不是 JSON"))
                auth = self._check(query, method, path)
                if auth is None:
                    return
                try:
                    status, obj = server_ref.dispatch(
                        method, path, query, body, auth)
                except Exception as exc:    # 未知路径永不 500 之外兜底
                    status, obj = 500, _err(f"内部错误: {exc}", 500)
                if obj is None:             # SSE 已自写响应
                    return
                self._send(status, obj)
                if path == "/api/shutdown" and status == 200:
                    threading.Thread(
                        target=server_ref.shutdown, daemon=True).start()

            def do_GET(self):
                if urlparse(self.path).path.rstrip("/").endswith("/stream"):
                    return server_ref.serve_sse(self)
                self._route("GET")

            def do_POST(self):
                self._route("POST")

            def do_DELETE(self):
                self._route("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]
        self._write_discovery()

    def _write_discovery(self) -> None:
        atomic_write_text(self.discovery_path, json.dumps({
            "pid": os.getpid(), "port": self.port, "token": self.token,
            "tokens": self.tokens,
            "scopes": sorted(SCOPE_TIERS["admin"]),
            "max_concurrency": self.adapter.max_concurrency,
            "capabilities": CAPABILITIES,
            "version": __version__, "protocol_version": PROTOCOL_VERSION,
            "started_ms": self.started_ms, "last_beat_ms": _now_ms(),
            "lease_seconds": 30}, ensure_ascii=False))
        try:
            os.chmod(self.discovery_path, 0o600)
        except OSError:
            pass

    def heartbeat(self) -> dict:
        self._write_discovery()
        tasks = self.adapter.queue._load()
        running = [t["id"] for t in tasks
                   if self.adapter.state_of(t) == "running"]
        return {"alive": True, "pid": os.getpid(), "port": self.port,
                "version": __version__,
                "protocol_version": PROTOCOL_VERSION,
                "queue_len": sum(1 for t in tasks
                                 if self.adapter.state_of(t) == "queued"),
                "current_task": running[0] if running else None,
                "current_tasks": running,
                "running_count": len(running),
                "max_concurrency": self.adapter.max_concurrency,
                "reconciled_at_startup": self.adapter.reconciled,
                "lease_seconds": 30, "capabilities": CAPABILITIES}

    def dispatch(self, method, path, query, body,
                 auth=("admin", "")):
        a = self.adapter
        tier, owner_id = auth
        if method == "GET" and path == "/api/heartbeat":
            return 200, self.heartbeat()
        if method == "POST" and path == "/api/task":
            return a.submit(body, owner_id=owner_id)
        if method == "GET" and path == "/api/tasks":
            group = (query.get("task_group_id") or [""])[0]
            tasks = [a.status(t) for t in a.queue.list(limit=200)]
            if group:
                tasks = [t for t in tasks
                         if t.get("task_group_id") == group]
            return 200, {"count": len(tasks), "tasks": tasks}
        if method == "POST" and path == "/api/shutdown":
            return 200, {"ok": True}
        m = re.match(r"^/api/task/([^/]+)$", path)
        if m and method == "GET":
            try:
                return 200, a.status(a.queue.get(m.group(1)))
            except ControlError:
                return 404, _err(f"未知任务: {m.group(1)}", 404)
        if m and method == "DELETE":
            return a.cancel(m.group(1), owner_id=owner_id,
                            is_admin=(tier == "admin"))
        m = re.match(r"^/api/events/([^/]+)$", path)
        if m and method == "GET":
            since = int((query.get("since") or ["0"])[0] or 0)
            return a.events(m.group(1), since=since)
        m = re.match(r"^/api/task-groups/([^/]+)$", path)
        if m and method == "GET":
            return a.group(m.group(1))
        return 404, _err(f"未知路径: {path}", 404)

    def serve_sse(self, handler) -> None:
        parsed = urlparse(handler.path)
        query = parse_qs(parsed.query)
        if handler._check(query, "GET",
                          parsed.path.rstrip("/")) is None:
            return
        m = re.match(r"^/api/events/([^/]+)/stream$",
                     parsed.path.rstrip("/"))
        if not m:
            return handler._send(404, _err("未知路径", 404))
        task_id = m.group(1)
        since = int((query.get("since") or ["0"])[0] or 0)
        status, obj = self.adapter.events(task_id, since=since)
        if status != 200:
            return handler._send(status, obj)
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()
        sent = since
        # 单连接最长 8 秒后关闭: 队列积压时任务终态可能很久, 长连接
        # 会让只读到 EOF 的客户端超时; 客户端按 §7.4 用 since 续传。
        deadline = time.monotonic() + 8.0
        try:
            while time.monotonic() < deadline:
                _, obj = self.adapter.events(task_id, since=sent)
                for line in (obj["events"].split("\n")
                             if obj["events"] else []):
                    ev = json.loads(line)
                    prefix = ("event: task_end\n"
                              if ev["type"] == "task_end" else "")
                    handler.wfile.write(
                        f"{prefix}data: {line}\n\n".encode())
                    sent = ev["seq"] + 1
                handler.wfile.flush()
                if obj["state"] in TERMINAL_STATES:
                    return
                time.sleep(0.3)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def serve_forever(self) -> None:
        self.httpd.serve_forever(poll_interval=0.2)

    def shutdown(self) -> None:
        self.adapter.shutdown_tasks()
        try:
            self.discovery_path.unlink()
        except OSError:
            pass
        self.httpd.shutdown()


# ── 客户端(spec §11: stdout 单 JSON + 稳定退出码) ──
def client_call(discovery: dict, method: str, path: str,
                body: dict | None = None, timeout: float = 10.0,
                scope: str = "admin"):
    token = (discovery.get("tokens") or {}).get(scope) \
        or discovery["token"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{discovery['port']}{path}", method=method,
        data=(json.dumps(body).encode() if body is not None else None),
        headers={TOKEN_HEADER: token,
                 "Content-Type": "application/json",
                 "X-Ctlplane-Protocol-Version": PROTOCOL_VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except ValueError:
            return e.code, {"error": str(e), "code": "E_INTERNAL"}

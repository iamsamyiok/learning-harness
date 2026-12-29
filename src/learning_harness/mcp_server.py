# -*- coding: utf-8 -*-
"""mcp_server — 最小可用 MCP stdio 服务器(把学习能力暴露给其它 Agent)。

与 tools/mcp_client.py 相对: client 让本 harness 调用外部 MCP 工具,
server 让外部 Agent(Cursor/Claude Code 等 MCP 宿主)调用本 harness 的
记忆检索与学习合同。纯标准库 JSON-RPC 2.0 over stdio, 无新依赖。

暴露的工具(全部经 SDK, 学习仍受自动合同治理, 没有绕过合同的写入口):
- memory_search: 按目标检索相关记忆(与 run 时注入同一套选择性检索)
- learning_health: 学习健康指标(准入率/拒绝原因/晋级回滚)
- learning_decisions: 最近的学习候选合同决定与原因码
- learn_candidate: 提交一条学习候选。调用方必须如实声明 passed
  (来源任务是否通过了确定性验收)与 evidence_refs; 合同照常判定
  准入/拒绝, 单次提交最多 E1 试用记忆。passed=null(unverified)
  的普通候选会被合同拒绝, 与 CLI 路径一致。

stdout 是协议通道: 本模块不向 stdout 打印任何非协议内容。
启动: learning-harness mcp-server [--data-dir DIR] [--namespace NAME]
"""
from __future__ import annotations

import json
import sys

from . import __version__
from .sdk import LearningHarness, LearningHarnessError

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict] = [
    {
        "name": "memory_search",
        "description": "Search learned memories relevant to a goal "
                       "(selective retrieval: relevance threshold + top-k + budget). "
                       "Returns injected memories and skip reasons.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {"type": "string", "description": "Task goal to match memories against"},
                "task_type": {"type": "string", "description": "Optional task type for scope matching"},
            },
            "required": ["goal"],
        },
    },
    {
        "name": "learning_health",
        "description": "Learning health metrics: admission rate, rejection reasons, "
                       "promotions/rollbacks, utility distribution.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "learning_decisions",
        "description": "Recent learning-candidate contract decisions with reason codes.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 20}},
        },
    },
    {
        "name": "learn_candidate",
        "description": "Submit a learning candidate to the automatic learning contract. "
                       "passed must truthfully state whether the source task passed "
                       "deterministic acceptance; evidence_refs must name real evidence. "
                       "The contract admits it as a capped E1 trial memory or rejects "
                       "it with reason codes — there is no way to publish outside it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "candidate": {
                    "type": "object",
                    "description": "Candidate with title, content, type "
                                   "(fact|convention|procedure|error_lesson|preference), "
                                   "scope {task_types|tools|keywords}, evidence_refs",
                },
                "passed": {"type": ["boolean", "null"],
                           "description": "Deterministic acceptance result of the source task"},
                "evidence_refs": {"type": "array", "items": {"type": "string"}},
                "task_type": {"type": "string"},
                "goal": {"type": "string", "description": "Source task goal (scope keywords)"},
            },
            "required": ["candidate", "passed", "evidence_refs"],
        },
    },
]


class McpServer:
    """一台 MCP 服务器 = 一个 SDK 实例(data_dir + namespace 隔离)。"""

    def __init__(self, data_dir: str = "./data", namespace: str = "default",
                 **embedding_kwargs):
        # embedding_kwargs 透传 SDK(embedding_mode/model/base_url/timeout);
        # siliconflow 的 key 仍只读环境变量, 不经 MCP 传递
        self.lh = LearningHarness(data_dir=data_dir, namespace=namespace,
                                  **embedding_kwargs)

    def close(self) -> None:
        self.lh.close()

    def handle(self, message: dict) -> dict | None:
        """处理一条 JSON-RPC 消息; 通知(无 id)返回 None。"""
        # 畸形消息(数组/params 非 dict)不能崩服务循环(2026-12-30 探针:
        # params=[1,2] 曾 AttributeError 杀掉整个 stdio 服务)
        if not isinstance(message, dict):
            return _error(None, -32600, "invalid request: not an object")
        method = str(message.get("method") or "")
        msg_id = message.get("id")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(msg_id, -32602, "invalid params: params must be an object")
        if msg_id is None:  # notification, 如 notifications/initialized
            return None
        try:
            result = self._dispatch(method, params)
        except _MethodNotFound:
            return _error(msg_id, -32601, f"method not found: {method}")
        except (LearningHarnessError, ValueError, KeyError, TypeError,
                AttributeError) as e:
            return _error(msg_id, -32602, f"invalid params: {e}")
        except Exception as e:  # 单条请求失败不杀服务, 后续请求照常
            return _error(msg_id, -32603, f"internal error: {type(e).__name__}")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "learning-harness", "version": __version__},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": TOOLS}
        if method == "tools/call":
            return self._call_tool(str(params.get("name") or ""),
                                   params.get("arguments") or {})
        raise _MethodNotFound(method)

    def _call_tool(self, name: str, args: dict) -> dict:
        if name == "memory_search":
            payload = self.lh.search(str(args["goal"]),
                                     task_type=args.get("task_type") or None)
        elif name == "learning_health":
            payload = self.lh.health()
        elif name == "learning_decisions":
            payload = {"decisions": self.lh.decisions(
                limit=max(1, min(200, int(args.get("limit") or 20))))}
        elif name == "learn_candidate":
            refs = [str(r) for r in (args.get("evidence_refs") or [])]
            candidate = dict(args.get("candidate") or {})
            candidate.setdefault("evidence_refs", refs)
            payload = {"disposition": self.lh.learn_candidate(
                candidate, passed=args.get("passed"), valid_refs=set(refs),
                task_type=str(args.get("task_type") or ""),
                goal=str(args.get("goal") or ""))}
        else:
            raise _MethodNotFound(f"tools/call {name}")
        return {"content": [{"type": "text",
                             "text": json.dumps(payload, ensure_ascii=False,
                                                default=str)}],
                "isError": False}


class _MethodNotFound(Exception):
    pass


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def serve_stdio(data_dir: str = "./data", namespace: str = "default",
                stdin=None, stdout=None,
                embedding_kwargs: dict | None = None) -> None:
    """逐行读 JSON-RPC 请求、逐行回响应, 直到 stdin 关闭。"""
    # Windows 管道 stdin 按代码页解码会把中文 JSON 静默变乱码: 走 buffer 显式 utf-8
    stdin = stdin or getattr(sys.stdin, "buffer", sys.stdin)
    stdout = stdout or getattr(sys.stdout, "buffer", sys.stdout)
    def _read_lines():
        for raw in stdin:
            yield raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    def _write(text: str):
        data = text + "\n"
        try:
            stdout.write(data.encode("utf-8"))
        except TypeError:
            stdout.write(data)
        stdout.flush()
    server = McpServer(data_dir=data_dir, namespace=namespace,
                       **(embedding_kwargs or {}))
    try:
        for line in _read_lines():
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                response = _error(None, -32700, "parse error")
                _write(json.dumps(response, ensure_ascii=False))
                continue
            response = server.handle(message)
            if response is not None:
                _write(json.dumps(response, ensure_ascii=False))
    finally:
        server.close()

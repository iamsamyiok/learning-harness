# -*- coding: utf-8 -*-
"""mcp_client — MCP stdio 客户端(2026-12-13, C1): 接入 MCP 服务器生态。

配置(config.toml [mcp_servers] 段):
  [mcp_servers.filesystem]
  command = "npx"
  args = ["-y", "@modelcontextprotocol/server-filesystem", "/path"]

启动时对每个 server 做 initialize → tools/list, 把工具转成本 harness 的工具定义注册进
ToolRegistry(approval=always —— 外部工具按最高风险对待)。工具调用走 tools/call,
结果取 content[0].text。超时/崩溃返回清晰错误, 不炸主循环。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time

from .workspace import tool

_JSON_TYPE = {"string": "str", "number": "number", "integer": "int",
              "boolean": "bool", "array": "list", "object": "dict"}


def _resolve_command(command: str, args: list[str],
                     os_name: str | None = None) -> list[str]:
    """Windows 上 npx 等是 .cmd 批处理, list 形式无 shell 直接 Popen 会
    FileNotFoundError/WinError 193。用 shutil.which(认 PATHEXT)解析,
    .cmd/.bat 用 cmd /c 包装。"""
    if (os_name or os.name) != "nt":
        return [command] + args
    resolved = shutil.which(command) or command
    if resolved.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", resolved] + args
    return [resolved] + args


class McpConnection:
    """一个 MCP stdio 服务器的连接: 进程存活期间保持 JSON-RPC 会话。"""

    def __init__(self, name: str, command: str, args: list[str], env: dict | None = None,
                 timeout_s: int = 30, cwd: str | None = None):
        self.name = name
        self.timeout_s = timeout_s
        env_full = dict(os.environ)
        env_full.update(env or {})
        argv = _resolve_command(command, list(args))
        popen_kw = {}
        if os.name == "nt":
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=env_full, cwd=cwd, text=True, encoding="utf-8",
                                     errors="replace", bufsize=1, **popen_kw)
        self._id = 0
        self._lock = threading.Lock()
        self.tools: list[dict] = []
        self._rpc("initialize", {"protocolVersion": "2024-11-05",
                                 "capabilities": {},
                                 "clientInfo": {"name": "learning-harness", "version": "0.4.0"}})
        resp = self._rpc("tools/list", {})
        self.tools = resp.get("tools") or []

    def _rpc(self, method: str, params: dict) -> dict:
        with self._lock:
            self._id += 1
            rid = self._id
            line = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method,
                               "params": params}, ensure_ascii=False)
            try:
                self.proc.stdin.write(line + "\n")
                self.proc.stdin.flush()
            except Exception as e:
                raise RuntimeError(f"MCP {self.name} 写入失败: {e}")
            deadline = time.time() + self.timeout_s
            while time.time() < deadline:
                out = self.proc.stdout.readline()
                if not out:
                    raise RuntimeError(f"MCP {self.name} 进程已退出")
                try:
                    resp = json.loads(out)
                except ValueError:
                    continue
                if resp.get("id") == rid:
                    if "error" in resp:
                        raise RuntimeError(f"MCP {self.name} {method}: "
                                           f"{json.dumps(resp['error'], ensure_ascii=False)[:150]}")
                    return resp.get("result") or {}
            raise RuntimeError(f"MCP {self.name} {method} 超时({self.timeout_s}s)")

    def call(self, tool_name: str, arguments: dict) -> str:
        resp = self._rpc("tools/call", {"name": tool_name, "arguments": arguments})
        parts = []
        for c in resp.get("content") or []:
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
        text = "\n".join(parts) if parts else json.dumps(resp, ensure_ascii=False)[:500]
        return f"[mcp:{self.name}/{tool_name}] {text[:4000]}"

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.terminate()
        except Exception:
            pass


def register_mcp_tools(registry, servers: dict, pre_opened: dict | None = None) -> list[str]:
    """把所有配置的 MCP server 的工具注册进 ToolRegistry。返回注册的工具名列表。
    pre_opened: Harness 级已开的长连接 {name: McpConnection} — registry 每次运行
    都会重建, 连接必须复用而不是每 registry 重开一个进程。"""
    registered: list[str] = []
    conns: dict = getattr(registry, "_mcp_connections", None)
    if conns is None:
        conns = {}
        registry._mcp_connections = conns
    for server_name, cfg in (servers or {}).items():
        try:
            conn = (pre_opened or {}).get(server_name)
            if conn is None:
                conn = McpConnection(server_name, cfg["command"],
                                     cfg.get("args") or [], cfg.get("env") or {},
                                     cwd=cfg.get("cwd"))
            conns[server_name] = conn
        except Exception as e:
            print(f"[mcp] {server_name} 连接失败(跳过): {str(e)[:120]}")
            continue
        for t in conn.tools:
            full = f"mcp.{server_name}.{t['name']}"
            args_spec = {}
            schema_props = (t.get("inputSchema") or {}).get("properties") or {}
            required = set((t.get("inputSchema") or {}).get("required") or [])
            for k, v in schema_props.items():
                typ = _JSON_TYPE.get(v.get("type"), "str")
                args_spec[k] = (typ, k in required)
            def _make(conn, tn):
                def fn(workspace_root, args):
                    return conn.call(tn, {k: v for k, v in (args or {}).items()})
                return fn
            TOOLS_BY_NAME = {"fn": _make(conn, t["name"]),
                             "description": f"[mcp:{server_name}] {t.get('description', '')}"[:300],
                             "args": args_spec, "risk": "high",
                             "side_effects": True, "approval": "always", "idempotent": False}
            registry._tools[full] = TOOLS_BY_NAME
            registered.append(full)
    return registered

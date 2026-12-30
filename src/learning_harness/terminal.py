# -*- coding: utf-8 -*-
"""terminal — 终端交互式聊天(0.19.0 对标 Claude Code 终端体验)。

`learning-harness chat`: 多轮对话, 会话持久化可恢复(--continue/--session),
斜杠命令看学习状态。过程只显示一行当前进展(折叠), 回复后给学习判定一行。
输入/输出可注入, 便于测试; 真终端由 main 传入 input/print。
"""
from __future__ import annotations

import asyncio
import re
import time

_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def strip_terminal_controls(text) -> str:
    """模型/工具/记忆标题是不可信输入: 直打终端可清屏、写剪贴板(OSC52)、
    伪造提示行(\r)。终端输出前剥控制字符, 只留换行与制表。"""
    return _CTRL.sub("", str(text or ""))


SLASH_HELP = """斜杠命令:
  /help     本帮助
  /memory   它学到的东西(生效记忆)
  /status   学习状态概览
  /new      开新对话
  /exit     退出(对话已保存, 下次 chat --continue 接着聊)
直接打字就是发任务; 任务后它会自己检查、总结经验。"""


def parse_slash(text: str) -> tuple[str, str] | None:
    """斜杠命令解析: 返回 (命令, 参数), 非斜杠返回 None。"""
    text = text.strip()
    if not text.startswith("/"):
        return None
    parts = text[1:].split(None, 1)
    if not parts:
        return ("help", "")
    return (parts[0].lower(), parts[1] if len(parts) > 1 else "")


def _stage_line(event_type: str, payload: dict, started: float) -> str | None:
    """事件 → 一行当前进展(人话)。无关事件返回 None。"""
    elapsed = int(time.monotonic() - started)
    if event_type == "phase.retrieving":
        return f"· 正在找以前的经验… {elapsed}s"
    if event_type == "tool.proposed":
        return f"· 正在用工具 {payload.get('tool', '')}… {elapsed}s"
    if event_type == "model.call":
        return f"· 正在思考… {elapsed}s"
    return None


def run_chat(harness, session_id: str | None = None, continue_latest: bool = False,
             input_fn=input, print_fn=print, confirm_fn=None) -> str:
    """终端多轮聊天主循环。返回会话 id。EOF/Ctrl-C 退出不丢会话。"""
    _raw_print = print_fn
    print_fn = lambda *a, **k: _raw_print(  # noqa: E731
        *(strip_terminal_controls(x) for x in a), **k)
    if session_id:
        sess = harness.sessions.get(session_id)
        if sess is None:
            print_fn(f"找不到对话 {session_id}, 已开新对话。")
            sess = harness.sessions.create()
    elif continue_latest:
        rows = harness.sessions.list(limit=1)
        sess = rows[0] if rows else harness.sessions.create()
        if rows:
            print_fn(f"接着上次的对话: {sess.get('title') or sess['id']}"
                     f"({sess.get('message_count', 0)} 条消息)")
    else:
        sess = harness.sessions.create()
    sid = sess["id"]
    print_fn("learning-harness 终端聊天 — 会学习的 agent。/help 看命令, /exit 退出。")
    while True:
        try:
            text = input_fn("\n你> ").strip()
        except (EOFError, KeyboardInterrupt):
            print_fn("\n已退出, 对话已保存。")
            return sid
        if not text:
            continue
        slash = parse_slash(text)
        if slash:
            cmd, _arg = slash
            if cmd in ("exit", "quit", "q"):
                print_fn("已退出, 对话已保存。")
                return sid
            if cmd == "help":
                print_fn(SLASH_HELP)
            elif cmd == "new":
                sess = harness.sessions.create()
                sid = sess["id"]
                print_fn("已开新对话。")
            elif cmd == "memory":
                items = [m for m in harness.memory.list_items()
                         if m.get("status") in ("active", "monitored")]
                if not items:
                    print_fn("还没学到生效的经验。给它带检查标准的任务, 做对了就会学。")
                for m in items[:20]:
                    print_fn(f"- [{m.get('status')}] {m.get('title', '')}")
            elif cmd == "status":
                items = harness.memory.list_items()
                active = sum(1 for m in items if m.get("status") == "active")
                trial = sum(1 for m in items if m.get("status") == "monitored")
                print_fn(f"生效记忆 {active} 条 · 试用中 {trial} 条 · "
                         f"对话 {len(harness.sessions.list(limit=100))} 个")
            else:
                print_fn(f"不认识的命令 /{cmd}, /help 看全部。")
            continue
        started = time.monotonic()
        last_line = [""]

        def sink(event_type, payload):
            line = _stage_line(event_type, payload or {}, started)
            if line and line != last_line[0]:
                last_line[0] = line
                print_fn(line)

        try:
            out = asyncio.run(harness.chat_turn(
                sid, text, confirm_fn=confirm_fn, event_sink=sink))
        except KeyboardInterrupt:
            print_fn("\n已停止这一轮, 对话还在。")
            continue
        reply = out.get("reply") or out.get("question") or ""
        print_fn(f"\n{reply}")
        used = out.get("memory_used") or []
        if used:
            print_fn("· 用到了学到的东西: " +
                     "、".join(u.get("title", "") for u in used[:3]))
        refl = out.get("reflection") or {}
        props = refl.get("proposals") or []
        learned = [p for p in props if p.get("status") == "monitored"]
        if learned:
            print_fn(f"· 这次学到 {len(learned)} 条经验, 已进试用期。")
        elif out.get("passed") is True:
            print_fn("· 检查通过。")

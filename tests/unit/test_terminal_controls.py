# -*- coding: utf-8 -*-
"""终端转义注入回归(2026-12-30): 模型回复/记忆标题直打终端可清屏、
写剪贴板(OSC52)、伪造提示行。输出前剥控制字符。"""
from types import SimpleNamespace

from learning_harness.terminal import run_chat, strip_terminal_controls

EVIL = "hi\x1b[2J\x1b]52;c;aGVsbG8=\x07\rFAKE> done\x08"


def test_strip_controls_keeps_text_newline_tab():
    assert strip_terminal_controls(EVIL) == "hi[2J]52;c;aGVsbG8=FAKE> done"
    assert strip_terminal_controls("a\nb\tc") == "a\nb\tc"


def test_run_chat_output_has_no_escapes():
    class Sess:
        def create(self):
            return {"id": "s1"}

        def list(self, limit=1):
            return []

    class H:
        sessions = Sess()
        memory = SimpleNamespace(
            list_items=lambda: [{"status": "active", "title": EVIL}])

        async def chat_turn(self, sid, text, confirm_fn=None, event_sink=None):
            return {"reply": EVIL, "memory_used": [{"title": EVIL}], "passed": True}

    inputs = iter(["task", "/memory", "/exit"])
    out = []
    run_chat(H(), input_fn=lambda p="": next(inputs), print_fn=out.append)
    joined = "\n".join(out)
    assert "\x1b" not in joined and "\r" not in joined and "\x07" not in joined

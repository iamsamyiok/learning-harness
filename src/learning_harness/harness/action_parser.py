# -*- coding: utf-8 -*-
"""action_parser — 严格单对象 JSON 行动协议(§23)。

只允许 tool_call / final / ask_user; 未知顶层字段剔除; Pydantic 校验;
一行里出现多个对象 → 拒绝。解析失败的"纠正请求"次数由调用方限制为 1 次。
"""
from __future__ import annotations

import json
import re

from ..core.schema import AskUserAction, FinalAction, ToolCallAction

PARSE_RETRY_NOTE = (
    "你的上一条输出不是合法的行动 JSON。只输出一个 JSON 对象"
    "(type 为 tool_call / final / ask_user 之一), 不要 Markdown 围栏、不要多个对象、不要解释文字。")


class ParsedAction:
    def __init__(self, kind: str, name: str = "", arguments: dict | None = None, content: str = ""):
        self.kind = kind  # tool_call | final | ask_user
        self.name = name
        self.arguments = arguments or {}
        self.content = content


def parse_action(text: str) -> tuple[ParsedAction | None, str | None]:
    """返回 (action, error_note)。action 为 None 时 error_note 说明原因。"""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None, PARSE_RETRY_NOTE
    try:
        value = json.loads(text[start:end + 1])
    except json.JSONDecodeError as e:
        return None, f"{PARSE_RETRY_NOTE} (JSON 解析失败: {e.msg})"
    if not isinstance(value, dict):
        return None, PARSE_RETRY_NOTE
    kind = value.get("type")
    try:
        if kind == "tool_call":
            model = ToolCallAction.model_validate(value)
            return ParsedAction("tool_call", model.name, dict(model.arguments)), None
        if kind == "final":
            return ParsedAction("final", content=FinalAction.model_validate(value).content), None
        if kind == "ask_user":
            return ParsedAction("ask_user", content=AskUserAction.model_validate(value).content), None
    except ValueError as e:
        first = str(e).splitlines()[1 if str(e).startswith("1 ") else 0:][:120]
        return None, f"{PARSE_RETRY_NOTE} (字段校验失败: {first})"
    return None, f"{PARSE_RETRY_NOTE} (未知 type: {kind})"

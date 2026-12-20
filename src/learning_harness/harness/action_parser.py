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
    def __init__(self, kind: str, name: str = "", arguments: dict | None = None, content: str = "",
                 salvaged: bool = False, repeats: int = 1):
        self.kind = kind  # tool_call | final | ask_user
        self.name = name
        self.arguments = arguments or {}
        self.content = content
        # salvaged: 从解释文字/重复退化输出中抢救出的第一个合法行动(2026-12-20 库存实测)
        self.salvaged = salvaged
        self.repeats = repeats  # 同一行动在一条回复里重复出现的次数(退化信号)


def _validate(value) -> ParsedAction | None:
    if not isinstance(value, dict):
        return None
    kind = value.get("type")
    try:
        if kind == "tool_call":
            m = ToolCallAction.model_validate(value)
            return ParsedAction("tool_call", m.name, dict(m.arguments))
        if kind == "final":
            return ParsedAction("final", content=FinalAction.model_validate(value).content)
        if kind == "ask_user":
            return ParsedAction("ask_user", content=AskUserAction.model_validate(value).content)
    except ValueError:
        return None
    return None


def _salvage(text: str) -> ParsedAction | None:
    """抢救退化输出: 解释文字里嵌一个 tool_call, 或同一 tool_call 重复刷屏。

    2026-12-20 Ark 库存任务实测: 模型推理正确, 却把同一 write_file JSON
    混在解释文字里重复十几次, 严格单对象解析整段拒绝, 纠正一次仍退化,
    文件没写出且 token 爆炸。规则: 扫出全部合法行动对象; 只有一个, 或
    全部是同名同参的同一 tool_call 时, 执行第一个并标记 repeats;
    多个不同行动仍拒绝(歧义, 不猜)。"""
    decoder = json.JSONDecoder()
    found: list[ParsedAction] = []
    idx = 0
    while True:
        start = text.find("{", idx)
        if start == -1:
            break
        try:
            value, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            idx = start + 1
            continue
        action = _validate(value)
        if action is not None:
            found.append(action)
            idx = start + end
        else:
            idx = start + 1
    if not found:
        return None
    first = found[0]
    same = all(a.kind == "tool_call" and a.name == first.name
               and a.arguments == first.arguments for a in found)
    if len(found) == 1 and first.kind == "tool_call":
        first.salvaged, first.repeats = True, 1
        return first
    if same and first.kind == "tool_call":
        first.salvaged, first.repeats = True, len(found)
        return first
    return None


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
        salvaged = _salvage(text)
        if salvaged is not None:
            return salvaged, None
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

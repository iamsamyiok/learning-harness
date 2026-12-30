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


_KIND_ALIASES = {"tool_call": "tool_call", "tool": "tool_call",
                 "function_call": "tool_call", "call_tool": "tool_call",
                 "final": "final", "answer": "final", "response": "final",
                 "reply": "final", "done": "final",
                 "ask_user": "ask_user", "question": "ask_user"}
_CONTENT_KEYS = ("content", "reply", "answer", "text", "message", "output")
_NAME_KEYS = ("name", "tool", "tool_name", "function")
_ARG_KEYS = ("arguments", "args", "parameters", "params", "input")


def _normalize(value) -> dict | None:
    """容错归一(2026-12-22 日志: 回复格式不对连重说两次, 白等两轮):
    action 代替 type、reply/answer 代替 content、tool/args 代替 name/arguments、
    arguments 是 JSON 字符串、缺 type 但形状明确 —— 都直接认, 不让模型重说。
    形状不明确(未知 type 又无工具名/内容)仍拒绝, 不猜。"""
    if not isinstance(value, dict):
        return None
    v = dict(value)
    kind = _KIND_ALIASES.get(str(v.get("type") or v.get("action") or "").strip().lower())
    name = next((v[k] for k in _NAME_KEYS if isinstance(v.get(k), str) and v[k]), "")
    content = next((v[k] for k in _CONTENT_KEYS
                    if isinstance(v.get(k), str) and v[k].strip()), "")
    if kind is None:
        if name:
            kind = "tool_call"
        elif content and not (v.get("type") or v.get("action")):
            kind = "final"
        else:
            return None
    if kind == "tool_call":
        args = next((v[k] for k in _ARG_KEYS if k in v), {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                return None
        if not name or not isinstance(args, dict):
            return None
        return {"type": "tool_call", "name": name, "arguments": args,
                "reason": str(v.get("reason") or "")}
    if not content:
        return None
    return {"type": kind, "content": content}


def _validate(value) -> ParsedAction | None:
    norm = _normalize(value)
    if norm is None:
        return None
    kind = norm["type"]
    try:
        if kind == "tool_call":
            m = ToolCallAction.model_validate(norm)
            return ParsedAction("tool_call", m.name, dict(m.arguments))
        if kind == "final":
            return ParsedAction("final", content=FinalAction.model_validate(norm).content)
        if kind == "ask_user":
            return ParsedAction("ask_user", content=AskUserAction.model_validate(norm).content)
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
    if len(found) == 1:
        first.salvaged, first.repeats = True, 1
        return first
    if same and first.kind == "tool_call":
        first.salvaged, first.repeats = True, len(found)
        return first
    return None


def _salvage_dsml(text: str) -> ParsedAction | None:
    """抢救 DSML 工具调用格式(2026-12-29 OpenRouter free 实测:
    particle-1 把工具调用写成 <｜DSML｜ invoke name="..."> 文本,
    零工具守卫重试仍零工具, 任务白失败)。只认单个 invoke 或同名
    同参重复; 多个不同调用歧义拒绝。参数 string="false" 按 JSON
    解析(数字/布尔), string="true" 保留原文。"""
    clean = text.replace("\u200b", "")
    invokes = re.findall(
        r'invoke\s+name="([^"]+)"\s*>(.*?)</[^>]*invoke\s*>',
        clean, re.S)
    if not invokes:
        return None
    parsed = []
    for name, body in invokes:
        args = {}
        for pname, is_str, value in re.findall(
                r'parameter\s+name="([^"]+)"(?:\s+string="(true|false)")?'
                r'\s*>(.*?)</[^>]*parameter\s*>', body, re.S):
            value = value.strip()
            if is_str == "false":
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    pass
            args[pname] = value
        parsed.append(ParsedAction("tool_call", name, args, salvaged=True))
    first = parsed[0]
    if all(a.name == first.name and a.arguments == first.arguments
           for a in parsed):
        first.repeats = len(parsed)
        return first
    # 多个不同 invoke 是显式有序调用(如先读 a.txt 再读 b.txt):
    # 执行第一个, 其余下一轮模型会再发; 整段拒绝会把 DSML 文本
    # 当最终回答泄漏给用户且任务白失败(2026-12-29 合并去重实测)
    first.repeats = 1
    return first


def parse_action(text: str) -> tuple[ParsedAction | None, str | None]:
    """返回 (action, error_note)。action 为 None 时 error_note 说明原因。"""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    dsml = _salvage_dsml(text)
    if dsml is not None:
        return dsml, None
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        # 像完整回答的纯文本直接当最终回答(容错): 让模型为格式重说两轮纯属白等;
        # 短句/重复退化文本仍走格式纠正(解析退化修复重试靠它触发)。
        sentences = [x for x in re.split(r"[。！？.!?\n]+", text) if x.strip()]
        repetitive = len(sentences) >= 3 and len(set(sentences)) <= len(sentences) // 2
        if len(text) >= 24 and not repetitive:
            return ParsedAction("final", content=text, salvaged=True), None
        return None, PARSE_RETRY_NOTE
    blob = text[start:end + 1]
    try:
        value = json.loads(blob)
    except json.JSONDecodeError:
        try:  # 尾逗号是模型最常见的 JSON 小毛病, 修掉直接认
            value = json.loads(re.sub(r",\s*([}\]])", r"\1", blob))
        except json.JSONDecodeError as e:
            salvaged = _salvage(text)
            if salvaged is not None:
                return salvaged, None
            return None, f"{PARSE_RETRY_NOTE} (JSON 解析失败: {e.msg})"
    action = _validate(value)
    if action is not None:
        # JSON 外还有解释文字时仍认(单对象), 但多对象歧义由 _salvage 规则把关
        if text[:start].strip() or text[end + 1:].strip():
            salvaged = _salvage(text)
            if salvaged is None:
                return None, PARSE_RETRY_NOTE
            return salvaged, None
        return action, None
    salvaged = _salvage(text)
    if salvaged is not None:
        return salvaged, None
    return None, f"{PARSE_RETRY_NOTE} (未知 type: {value.get('type') if isinstance(value, dict) else type(value).__name__})"

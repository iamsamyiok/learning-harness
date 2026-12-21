# -*- coding: utf-8 -*-
"""temporal — 时序图谱(吸收批次 A, 借思想不借代码)。

记忆带生效/失效时间(valid_from / valid_until): 事实有自己的有效期,
与试用 TTL(expires_at, 治理观察期)是两回事, 不混用。
- valid_from 之前 / valid_until 之后: 不注入(检索过滤, fail-closed);
- 冲突时新记忆 supersede 旧记忆: 旧记忆 valid_until 收口到取代时刻,
  superseded_by / supersedes 双向链接保留, 演变时间线可查;
- 窗口非法(解析失败或 until <= from): 视为无效, 不注入, 不猜测修复。
旧数据无 valid_from 时以 created_at 为生效时刻(迁移回填同理)。
"""
from __future__ import annotations

import datetime


def parse_ts(value) -> datetime.datetime | None:
    """ISO 时间 → aware UTC datetime; 空/非法返回 None(调用方决定 fail-closed)。"""
    if not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def normalize_ts(value) -> str | None:
    """任意 ISO 输入 → UTC isoformat; 空返回 None, 非法抛 ValueError。"""
    if value is None or str(value).strip() == "":
        return None
    dt = parse_ts(value)
    if dt is None:
        raise ValueError(f"时间格式非法: {str(value)[:40]}")
    return dt.isoformat()


def validate_window(valid_from, valid_until) -> tuple[str | None, str | None]:
    """校验并规范化有效期窗口; 非法抛 ValueError(合同据此拒绝候选)。"""
    vf = normalize_ts(valid_from)
    vu = normalize_ts(valid_until)
    if vf and vu and parse_ts(vu) <= parse_ts(vf):
        raise ValueError("valid_until 必须晚于 valid_from")
    return vf, vu


def validity_window(item: dict) -> tuple[str | None, str | None]:
    """条目的 (valid_from, valid_until): 列优先, 旧内容字段兜底,
    valid_from 缺失时以 created_at 为生效时刻。"""
    content = item.get("content") or {}
    vf = item.get("valid_from") or content.get("valid_from") or item.get("created_at")
    vu = item.get("valid_until") or content.get("valid_until")
    return (str(vf) if vf else None, str(vu) if vu else None)


def validity_state(item: dict,
                   now: datetime.datetime | None = None) -> dict:
    """当前时刻的有效性判定: current / not_yet_valid / expired / invalid。

    非空但解析失败、或窗口倒置 → invalid(fail-closed, 不注入)。"""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    vf_raw, vu_raw = validity_window(item)
    vf, vu = parse_ts(vf_raw), parse_ts(vu_raw)
    if (vf_raw and vf is None) or (vu_raw and vu is None) \
            or (vf and vu and vu < vf):  # vu==vf: 同刻取代收口, 是 expired 不是 invalid
        return {"state": "invalid", "valid_from": vf_raw, "valid_until": vu_raw,
                "injectable": False, "reason": "invalid_validity_window"}
    if vf and now < vf:
        return {"state": "not_yet_valid", "valid_from": vf_raw,
                "valid_until": vu_raw, "injectable": False,
                "reason": "not_yet_valid"}
    if vu and now >= vu:
        return {"state": "expired", "valid_from": vf_raw, "valid_until": vu_raw,
                "injectable": False, "reason": "validity_expired"}
    return {"state": "current", "valid_from": vf_raw, "valid_until": vu_raw,
            "injectable": True, "reason": ""}


def is_currently_valid(item: dict,
                       now: datetime.datetime | None = None) -> bool:
    return validity_state(item, now)["injectable"]


def _redact(text: str) -> str:
    try:
        from .advanced import redact_text
        return redact_text(str(text or ""))[:200]
    except Exception:
        return str(text or "")[:200]


def build_timeline(item: dict, versions: list[dict] | None = None,
                   approvals: list[dict] | None = None,
                   related: dict | None = None,
                   now: datetime.datetime | None = None) -> dict:
    """一条记忆的演变时间线: 生效/版本/治理决定/被取代/失效, 按时间排序。

    related: {memory_id: item} 用于把 supersedes/superseded_by 链接展开标题。
    内容摘要脱敏截断; 时间线是审计视图, 不回显密钥/PII 原文。"""
    related = related or {}
    vf, vu = validity_window(item)
    events: list[dict] = []

    def add(at, kind, detail, **extra):
        if at:
            events.append({"at": str(at), "kind": kind,
                           "detail": _redact(detail), **extra})

    add(item.get("created_at"), "created", f"记忆创建: {item.get('title', '')}")
    if vf and vf != item.get("created_at"):
        add(vf, "valid_from", "开始生效")
    for v in versions or []:
        content = v.get("content") or {}
        marks = [k for k in ("invalidated", "rolled_back", "revoked",
                             "lesson_promoted") if content.get(k)]
        add(v.get("created_at"), "version",
            f"版本 v{v.get('version')}"
            + (f"({', '.join(marks)})" if marks else "")
            + f": {content.get('content', '')}",
            version=v.get("version"))
    for a in approvals or []:
        scope = a.get("scope") or {}
        add(a.get("created_at"), "decision",
            f"{a.get('decision', '')} by {a.get('actor', '')}"
            + (f": {scope.get('reason', '')}" if scope.get("reason") else ""),
            decision=a.get("decision"), actor=a.get("actor"),
            reason_code=scope.get("reason_code", ""))
    for old_id in item.get("supersedes") or []:
        old = related.get(old_id) or {}
        add(old.get("valid_until") or vf, "supersedes",
            f"取代旧记忆 {old_id} {old.get('title', '')}",
            target_id=old_id)
    if item.get("superseded_by"):
        by = related.get(item["superseded_by"]) or {}
        add(vu, "superseded_by",
            f"被新记忆 {item['superseded_by']} {by.get('title', '')} 取代",
            target_id=item["superseded_by"])
    if vu:
        add(vu, "valid_until", "失效(此后不再注入)")
    if item.get("expires_at"):
        add(item["expires_at"], "trial_expires", "试用观察期到期(治理 TTL)")
    events.sort(key=lambda e: (parse_ts(e["at"]) is None,
                               parse_ts(e["at"]) or datetime.datetime.max.replace(
                                   tzinfo=datetime.timezone.utc)))
    return {
        "id": item.get("id"), "title": item.get("title", ""),
        "status": item.get("status"), "item_type": item.get("item_type"),
        "valid_from": vf, "valid_until": vu,
        "validity": validity_state(item, now),
        "superseded_by": item.get("superseded_by"),
        "supersedes": list(item.get("supersedes") or []),
        "events": events,
    }

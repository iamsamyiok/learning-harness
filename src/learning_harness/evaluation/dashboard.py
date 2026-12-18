# -*- coding: utf-8 -*-
"""dashboard — 学习仪表盘(M6): 学到什么/生效记忆/避免重复失败/token 趋势。

纯函数聚合已有记录, 不产生新结论: "生效"只指已晋级且注入后有已验证
成功的记忆; 学习是否有效仍由配对 benchmark 判定, 仪表盘如实标注。
"""
from __future__ import annotations

import html

from ..learning.curriculum import failure_distribution
from ..learning.distill import credit_report
from ..memory.advanced import health_metrics
from ..memory.typing import canonical_type, is_weak, type_summary


def _brief(m: dict) -> dict:
    return {"id": m["id"], "title": m.get("title", ""),
            "memory_type": canonical_type(item=m), "status": m.get("status"),
            "evidence_level": (m.get("content") or {}).get("evidence_level"),
            "injections": m.get("usage_count", 0) or 0,
            "verified": m.get("verified_outcomes", 0) or 0,
            "regressions": m.get("regression_count", 0) or 0,
            "weak_injection": is_weak(m)}


def token_trend(runs: list[dict], bucket_size: int = 5) -> list[dict]:
    """按运行顺序分桶的 prompt token 趋势(runs 含 prompt_tokens 时)。"""
    rows = [r for r in runs or []
            if isinstance(r.get("prompt_tokens"), (int, float))]
    out = []
    for i in range(0, len(rows), max(1, bucket_size)):
        chunk = rows[i:i + bucket_size]
        out.append({"bucket": len(out), "n": len(chunk),
                    "avg_prompt_tokens": round(
                        sum(r["prompt_tokens"] for r in chunk) / len(chunk), 1),
                    "total_prompt_tokens": int(
                        sum(r["prompt_tokens"] for r in chunk))})
    return out


def build_dashboard(proposals: list[dict], memories: list[dict],
                    approvals: list[dict] | None = None,
                    runs: list[dict] | None = None) -> dict:
    memories = memories or []
    injectable = [m for m in memories
                  if m.get("status") in ("active", "monitored")]
    learned = sorted(injectable, key=lambda m: m.get("created_at") or "",
                     reverse=True)[:20]
    effective = [m for m in injectable
                 if m.get("status") == "active"
                 and (m.get("verified_outcomes") or 0) > 0]
    effective.sort(key=lambda m: -(m.get("verified_outcomes") or 0))
    lessons = [m for m in memories
               if canonical_type(item=m) == "error_lesson"]
    promoted_lessons = [m for m in lessons
                        if m.get("status") == "active" and not is_weak(m)]
    return {
        "health": health_metrics(proposals or [], memories, approvals or []),
        "memories_by_type": type_summary(memories),
        "learned_recently": [_brief(m) for m in learned],
        "effective_memories": [_brief(m) for m in effective[:20]],
        "avoided_repeat_failures": {
            "error_lessons_total": len(lessons),
            "error_lessons_promoted": len(promoted_lessons),
            "error_lessons_weak": sum(1 for m in lessons if is_weak(m)),
            "verified_after_lesson_injection": sum(
                m.get("verified_outcomes", 0) or 0 for m in lessons),
            "promoted": [_brief(m) for m in promoted_lessons[:20]],
            "note": "避坑规则转正数与注入后验证数是过程指标, "
                    "不证明因果收益; 收益由配对 benchmark 判定",
        },
        "failure_distribution": failure_distribution(
            proposals or [], memories, runs or []),
        "credit": credit_report(memories),
        "token_trend": token_trend(runs or []),
        "invalidated": [_brief(m) for m in memories
                        if m.get("status") == "invalidated"][:20],
    }


def runs_with_tokens(db, limit: int = 200) -> list[dict]:
    """runs + 每运行 prompt_tokens 合计(来自 model_calls.usage_json)。"""
    import json as _json
    out = []
    try:
        rows = db.query(
            "SELECT r.id, r.status, r.started_at FROM runs r "
            "ORDER BY r.started_at ASC LIMIT ?", (limit,))
        usage = {}
        for r in db.query("SELECT run_id, usage_json FROM model_calls"):
            try:
                u = _json.loads(r["usage_json"] or "{}")
            except (TypeError, ValueError):
                u = {}
            usage[r["run_id"]] = usage.get(r["run_id"], 0) + int(
                u.get("prompt_tokens") or 0)
        for r in rows:
            out.append({"id": r["id"], "status": r["status"],
                        "prompt_tokens": usage.get(r["id"], 0)})
    except Exception:
        return []
    return out


def render_html(dashboard: dict) -> str:
    """独立 HTML 仪表盘(转义全部动态文本, 无外部资源)。"""
    h = dashboard.get("health") or {}
    esc = html.escape

    def rows(items, cols):
        if not items:
            return '<p class="empty">(暂无)</p>'
        body = "".join(
            "<tr>" + "".join(f"<td>{esc(str(it.get(c, '')))}</td>"
                             for c in cols) + "</tr>" for it in items)
        head = "".join(f"<th>{esc(c)}</th>" for c in cols)
        return f"<table><tr>{head}</tr>{body}</table>"

    trend = dashboard.get("token_trend") or []
    max_tok = max((t["avg_prompt_tokens"] for t in trend), default=0) or 1
    bars = "".join(
        f'<div class="bar"><span>#{t["bucket"]}</span>'
        f'<i style="width:{int(100 * t["avg_prompt_tokens"] / max_tok)}%"></i>'
        f'<span>{t["avg_prompt_tokens"]}</span></div>' for t in trend) \
        or '<p class="empty">(暂无 token 数据)</p>'
    avoided = dashboard.get("avoided_repeat_failures") or {}
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>learning-harness 学习仪表盘</title>
<style>body{{font-family:system-ui,sans-serif;margin:24px;color:#252A32}}
table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ECECF1;
padding:6px 8px;text-align:left;font-size:13px}}.empty{{color:#8E8E93}}
.bar{{display:flex;gap:8px;align-items:center;font-size:12px}}
.bar i{{display:block;height:12px;background:#5B7CFA;border-radius:4px;min-width:2px}}
</style></head><body>
<h1>学习仪表盘</h1>
<p>提案 {h.get('proposals_total', 0)} · 准入率 {h.get('admission_rate')} ·
晋级 {h.get('promotions', 0)} · 回滚 {h.get('rollbacks', 0)} ·
注入 {h.get('total_injections', 0)} 次 · 注入后验证 {h.get('verified_after_injection', 0)} 次</p>
<h2>最近学到什么</h2>
{rows(dashboard.get('learned_recently') or [],
      ['title', 'memory_type', 'status', 'evidence_level', 'verified'])}
<h2>生效记忆(active 且注入后验证成功)</h2>
{rows(dashboard.get('effective_memories') or [],
      ['title', 'memory_type', 'injections', 'verified', 'regressions'])}
<h2>避免重复失败</h2>
<p>错误教训 {avoided.get('error_lessons_total', 0)} 条 · 已转正
{avoided.get('error_lessons_promoted', 0)} · 弱注入中
{avoided.get('error_lessons_weak', 0)} · 注入后验证
{avoided.get('verified_after_lesson_injection', 0)} 次。
{esc(str(avoided.get('note', '')))}</p>
<h2>Token 趋势(每桶平均 prompt tokens)</h2>
{bars}
</body></html>"""

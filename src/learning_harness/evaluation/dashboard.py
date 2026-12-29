# -*- coding: utf-8 -*-
"""dashboard — 学习仪表盘(M6): 学到什么/生效记忆/避免重复失败/token 趋势。

纯函数聚合已有记录, 不产生新结论: "生效"只指已晋级且注入后有已验证
成功的记忆; 学习是否有效仍由配对 benchmark 判定, 仪表盘如实标注。
"""
from __future__ import annotations

import datetime
import html
from collections import Counter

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
    import math
    rows = [r for r in runs or [] if isinstance(r, dict)
            and isinstance(r.get("prompt_tokens"), (int, float))
            and not isinstance(r.get("prompt_tokens"), bool)
            and math.isfinite(r["prompt_tokens"]) and r["prompt_tokens"] >= 0]
    try:
        bucket_size = int(bucket_size)
    except (TypeError, ValueError):
        bucket_size = 5
    bucket_size = max(1, bucket_size)
    out = []
    for i in range(0, len(rows), bucket_size):
        chunk = rows[i:i + bucket_size]
        out.append({"bucket": len(out), "n": len(chunk),
                    "avg_prompt_tokens": round(
                        sum(r["prompt_tokens"] for r in chunk) / len(chunk), 1),
                    "total_prompt_tokens": int(
                        sum(r["prompt_tokens"] for r in chunk))})
    return out


# ── 进步可视化(差距项4): 给小白看的人话字段, 口径如实标注 ──
_KIND_LABELS = {
    "fact": "记住的事实",
    "convention": "做事习惯",
    "procedure": "做事流程",
    "error_lesson": "避坑经验",
    "preference": "你的偏好",
}
_STATUS_LABELS = {
    "active": "已经学会，正在用",
    "monitored": "刚学会，还在试用",
    "invalidated": "已经停用",
    "rolled_back": "已经撤回",
    "deprecated": "已经过期停用",
}
# 曲线最多画最近一年; 更早的只进累计数, 避免多年数据把响应撑爆
_CURVE_MAX_DAYS = 366


def _count(value) -> int:
    """计数清洗: 负数/布尔/脏值一律按 0, 小数截断。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(0, int(value))


def _parse_moment(value) -> datetime.datetime | None:
    if not value:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _memory_title(m: dict) -> str:
    title = str(m.get("title") or "").strip()
    if not title:
        content = m.get("content") or {}
        if isinstance(content, dict):
            title = str(content.get("title") or content.get("summary")
                        or content.get("content") or "").strip()
    title = " ".join(title.split())
    return title[:80] or "一条没起名字的经验"


def _recent_item(m: dict) -> dict:
    moment = _parse_moment(m.get("created_at"))
    used = _count(m.get("usage_count"))
    helpful = _count(m.get("verified_outcomes"))
    kind = _KIND_LABELS.get(canonical_type(item=m), "学到的经验")
    status = _STATUS_LABELS.get(str(m.get("status") or ""), "状态不详")
    if used == 0:
        usage_label = "还没用上过"
    elif helpful:
        usage_label = f"用过 {used} 次，其中 {helpful} 次做对了"
    else:
        usage_label = f"用过 {used} 次，还没有做对的记录"
    return {
        "id": m.get("id"),
        "title": _memory_title(m),
        "kind_label": kind,
        "type_label": kind,
        "status_label": status,
        "learned_at": str(m.get("created_at") or "") or None,
        "learned_on": moment.date().isoformat() if moment else None,
        # 中文不进 strftime 格式串: Windows 英文 locale(cp1252) 下
        # 格式串按 locale 编码, '年' 会 UnicodeEncodeError
        "learned_label": (f"{moment.year}年{moment.month:02d}月"
                          f"{moment.day:02d}日 学到" if moment
                          else "学到时间不详"),
        "used_count": used,
        "helpful_count": helpful,
        "usage_label": usage_label,
    }


def build_progress(memories: list[dict] | None) -> dict:
    """进步数据: 按日学到条数曲线 + 被用次数 + 帮上忙率 + 最近学到。

    口径(不夸大):
    - total_learned 是发布过的全部记忆(含后来停用的), usable_count 是
      现在还能用的(active+monitored);
    - used_count 是全部记忆被用上的总次数;
    - helpful_rate = 用上后做对次数 ÷ 有明确结果次数(做对+没做对),
      没有明确结果时为 None(不是 0%); 它只说明"用上之后做对了",
      不证明是这条经验导致的, 真变强仍看配对 benchmark。
    曲线按记忆 created_at 的日期分桶, 日期之间的空缺补 0; 跨度超过
    一年时只画最近 366 天, 更早的条数计入累计起点。
    """
    memories = [m for m in (memories or []) if isinstance(m, dict)]
    usable = [m for m in memories if m.get("status") in ("active", "monitored")]
    used = sum(_count(m.get("usage_count")) for m in memories)
    helpful = sum(_count(m.get("verified_outcomes")) for m in memories)
    not_helpful = sum(_count(m.get("regression_count")) for m in memories)
    judged = helpful + not_helpful
    rate = round(helpful / judged, 3) if judged else None
    percent = round(rate * 100, 1) if rate is not None else None
    if percent is not None and float(percent).is_integer():
        percent = int(percent)

    per_day: Counter = Counter()
    undated = 0
    for m in memories:
        moment = _parse_moment(m.get("created_at"))
        if moment:
            per_day[moment.date()] += 1
        else:
            undated += 1
    curve: list[dict] = []
    first_on = last_on = None
    if per_day:
        first_on, last_on = min(per_day), max(per_day)
        start = max(first_on, last_on - datetime.timedelta(days=_CURVE_MAX_DAYS - 1))
        cumulative = sum(n for day, n in per_day.items() if day < start)
        day = start
        while day <= last_on:
            new = per_day.get(day, 0)
            cumulative += new
            curve.append({
                "date": day.isoformat(),
                "label": f"{day.month}月{day.day}日",
                "new_count": new,
                "learned_count": new,
                "cumulative_count": cumulative,
                "total_count": cumulative,
            })
            day += datetime.timedelta(days=1)

    recent = sorted(
        usable,
        key=lambda m: (_parse_moment(m.get("created_at"))
                       or datetime.datetime.min.replace(
                           tzinfo=datetime.timezone.utc)),
        reverse=True)[:10]

    if not memories:
        summary = "还没学到东西。让它干几件活，它会把学到的经验记在这里。"
    elif rate is None:
        summary = (f"一共学到 {len(memories)} 条，现在能用 {len(usable)} 条；"
                   f"用过 {used} 次，还没有能判断帮没帮上忙的结果。")
    else:
        summary = (f"一共学到 {len(memories)} 条，现在能用 {len(usable)} 条；"
                   f"用过 {used} 次，有明确结果时帮上忙率 {percent}%"
                   f"（{judged} 次里做对 {helpful} 次）。")
    return {
        "has_data": bool(memories),
        "empty_message": None if memories else
            "还没学到东西。让它干几件活，它会把学到的经验记在这里。",
        "summary_label": summary,
        "review_due": [ {"title": m.get("title",""), "hint": "好久没用上了, 下次相关任务会主动想起它"} for m in usable if _count(m.get("usage_count"))==0][:5],
        "review_hint": "间隔重复: 学到的经验会在相关任务里被主动想起, 用对了更牢固, 用错了自动降级。",
        "total_learned": len(memories),
        "usable_count": len(usable),
        "settled_count": sum(1 for m in memories if m.get("status") == "active"),
        "trial_count": sum(1 for m in memories if m.get("status") == "monitored"),
        "used_count": used,
        "memories_used_count": sum(1 for m in memories
                                   if _count(m.get("usage_count")) > 0),
        "helpful_count": helpful,
        "not_helpful_count": not_helpful,
        "judged_use_count": judged,
        "helpful_rate": rate,
        "helpful_rate_percent": percent,
        "helpful_rate_label": (f"{percent}%" if percent is not None
                               else "还没有足够数据"),
        "learned_by_day": curve,
        "first_learned_on": first_on.isoformat() if first_on else None,
        "last_learned_on": last_on.isoformat() if last_on else None,
        "undated_count": undated,
        "recently_learned": [_recent_item(m) for m in recent],
        "note": "帮上忙率只看用上之后有没有做对，不等于这条经验导致了做对；"
                "是否真的变强，仍看对照测试。",
    }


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
        "progress": build_progress(memories),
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
    progress = dashboard.get("progress") or {}
    curve = progress.get("learned_by_day") or []
    max_cum = max((d.get("cumulative_count", 0) for d in curve), default=0) or 1
    curve_bars = "".join(
        f'<div class="bar"><span>{esc(str(d.get("label", "")))}</span>'
        f'<i style="width:{int(100 * d.get("cumulative_count", 0) / max_cum)}%"></i>'
        f'<span>新学 {esc(str(d.get("new_count", 0)))} · 一共 {esc(str(d.get("cumulative_count", 0)))} 条</span></div>'
        for d in curve) or '<p class="empty">(还没有按日数据)</p>'
    recent_rows = rows(progress.get("recently_learned") or [],
                       ["title", "kind_label", "status_label",
                        "learned_label", "usage_label"])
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
<h2>进步</h2>
<p>{esc(str(progress.get('summary_label') or progress.get('empty_message') or ''))}</p>
{curve_bars}
{recent_rows}
<p>{esc(str(progress.get('note', '')))}</p>
<p>提案 {esc(str(h.get('proposals_total', 0)))} · 准入率 {esc(str(h.get('admission_rate')))} ·
晋级 {esc(str(h.get('promotions', 0)))} · 回滚 {esc(str(h.get('rollbacks', 0)))} ·
注入 {esc(str(h.get('total_injections', 0)))} 次 · 注入后验证 {esc(str(h.get('verified_after_injection', 0)))} 次</p>
<h2>最近学到什么</h2>
{rows(dashboard.get('learned_recently') or [],
      ['title', 'memory_type', 'status', 'evidence_level', 'verified'])}
<h2>生效记忆(active 且注入后验证成功)</h2>
{rows(dashboard.get('effective_memories') or [],
      ['title', 'memory_type', 'injections', 'verified', 'regressions'])}
<h2>避免重复失败</h2>
<p>错误教训 {esc(str(avoided.get('error_lessons_total', 0)))} 条 · 已转正
{esc(str(avoided.get('error_lessons_promoted', 0)))} · 弱注入中
{esc(str(avoided.get('error_lessons_weak', 0)))} · 注入后验证
{esc(str(avoided.get('verified_after_lesson_injection', 0)))} 次。
{esc(str(avoided.get('note', '')))}</p>
<h2>Token 趋势(每桶平均 prompt tokens)</h2>
{bars}
</body></html>"""

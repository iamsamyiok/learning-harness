# -*- coding: utf-8 -*-
"""retriever — 记忆检索(§8.1 / §25): 召回 → 元数据过滤 → scope 适用性 → 状态与时效
→ 去重 → 分维度排序 → 预算裁剪 → 写检索日志。

排序把 相关性/证据等级/样本支持/观察到的效用/风险惩罚 分开记录,
不压成一个无法解释的"可信度"。
"""
from __future__ import annotations

import datetime
import re

EVIDENCE_SCORE = {"E0": 0.2, "E1": 0.4, "E2": 0.6, "E3": 0.85, "E4": 1.0}
_WORD = re.compile(r"[a-z0-9]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


def tokens(text: str) -> set[str]:
    """英文按词, 中文按相邻两字(bigram); 单个孤立汉字按字。"""
    text = (text or "").lower()
    out = set(_WORD.findall(text))
    for chunk in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(chunk) == 1:
            out.add(chunk)
        else:
            out.update(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return out


def keyword_tokens(values) -> set[str]:
    out: set[str] = set()
    for v in values or []:
        for part in re.split(r"[_\-\s/]+", str(v).lower()):
            if len(part) >= 2:
                out.add(part)
    return out


def scope_applies(scope: dict, goal_text: str, task_type: str | None) -> bool:
    """MEM-005: scope 有条件且条件不满足 → 不注入。"""
    types = scope.get("task_types") or []
    if task_type and types:
        return task_type in types
    keys = keyword_tokens(types) | keyword_tokens(scope.get("tools") or []) \
        | keyword_tokens(scope.get("preconditions") or [])
    if not keys:
        return True  # 无适用范围限制
    goal_tokens = tokens(goal_text)
    return bool(keys & goal_tokens) or any(k in goal_text.lower() for k in keys)


def is_expired(item: dict, now: datetime.datetime | None = None) -> bool:
    exp = item.get("expires_at")
    if not exp:
        return False
    try:
        exp_dt = datetime.datetime.fromisoformat(exp.replace("Z", "+00:00"))
    except ValueError:
        return True
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if exp_dt.tzinfo is None:
        exp_dt = exp_dt.replace(tzinfo=datetime.timezone.utc)
    return exp_dt < now


class Retriever:
    RANKING_VERSION = "v2-2026-12"

    def __init__(self, repo, log_repo=None):
        self.repo = repo
        self.log_repo = log_repo

    @staticmethod
    def smooth_utility(verified: int, regressions: int) -> float:
        """小样本平滑: 0 次记录时为 0.5, 而不是 0% 或 100%。"""
        return (verified + 1) / (verified + regressions + 2)

    def rank(self, items: list[dict], goal_text: str,
             tool_names: set | None = None) -> list[dict]:
        goal_tokens = tokens(goal_text)
        ranked = []
        for it in items:
            text = f"{it.get('title', '')} {it.get('content', {}).get('content', '')}"
            overlap = len(goal_tokens & tokens(text))
            tool_bonus = 0.0
            if tool_names:
                scope_tools = set((it.get('scope') or {}).get('tools') or [])
                if scope_tools and (scope_tools & tool_names):
                    tool_bonus = 0.3
            parts = {
                "relevance": min(1.0, overlap / 3),
                "evidence": EVIDENCE_SCORE.get(it.get("content", {}).get("evidence_level", "E1"), 0.4),
                "utility": self.smooth_utility(it.get("verified_outcomes", 0) or 0,
                                               it.get("regression_count", 0) or 0),
                "support": 1.0 if len(it.get("support_runs", [])) >= 3 else 0.3,
                "risk_penalty": 0.5 if (it.get("regression_count", 0) or 0) > 0 else 0.0,
            }
            score = (0.40 * parts["relevance"] + 0.25 * parts["evidence"]
                     + tool_bonus
                     + 0.15 * parts["utility"] + 0.20 * parts["support"] - parts["risk_penalty"])
            ranked.append({**it, "score": round(score, 3), "score_parts": parts})
        ranked.sort(key=lambda x: (-x["score"], x.get("created_at", "")))
        return ranked

    def retrieve(self, goal_text: str, task_type: str | None = None,
                 budget_chars: int = 3000, run_id: str = "",
                 tool_names: set | None = None,
                 query: str | None = None) -> dict:
        injected, skipped = [], []
        used = 0
        try:
            items = self.repo.list_items(status="active")
            fts_ids = None
            if query:
                fts_ids = {r["item_id"] for r in self.repo.search_fts(query)}
            for it in items:
                if is_expired(it):
                    skipped.append({"id": it["id"], "reason": "expired"})
                elif fts_ids is not None and it["id"] not in fts_ids:
                    skipped.append({"id": it["id"], "reason": "not_in_fts_results"})
                elif not scope_applies(it.get("scope") or {}, goal_text, task_type):
                    skipped.append({"id": it["id"], "reason": "scope_mismatch"})
                else:
                    injected.append(it)
            ranked = self.rank(injected, goal_text, tool_names=tool_names)
            injected, over = [], []
            for it in ranked:
                block = self.format_item(it)
                if used + len(block) <= budget_chars:
                    injected.append({**it, "block": block})
                    used += len(block)
                else:
                    over.append({"id": it["id"], "reason": "budget"})
            skipped.extend(over)
            for it in injected:  # EVA-004: 记录"被注入"(≠被使用 ≠有效)
                self.repo.bump_usage(it["id"])
            if self.log_repo:
                self.log_repo.log(run_id, query or goal_text[:200],
                                  [{"id": i["id"], "score": i["score"], "parts": i["score_parts"]}
                                   for i in ranked],
                                  [i["id"] for i in injected], self.RANKING_VERSION, skipped)
        except Exception as e:  # 检索失败 → 降级为无记忆执行, 不阻断主任务
            return {"injected": [], "skipped": skipped, "budget_used": 0,
                    "error": f"{type(e).__name__}: {e}", "ranking_version": self.RANKING_VERSION}
        return {"injected": injected, "skipped": skipped, "budget_used": used,
                "ranking_version": self.RANKING_VERSION}

    @staticmethod
    def format_item(it: dict) -> str:
        meta = ", ".join(x for x in [
            it.get("item_type"),
            it.get("content", {}).get("evidence_level", ""),
            f"验证通过 {it.get('verified_outcomes', 0)} 次" if it.get("verified_outcomes") else "",
        ] if x)
        return f"- [{meta}] {it.get('title', '')}: {it.get('content', {}).get('content', '')}"

    @classmethod
    def to_prompt_message(cls, retrieval: dict) -> dict | None:
        if not retrieval.get("injected"):
            return None
        body = "\n".join(it["block"] for it in retrieval["injected"])
        text = ("[learned experience] 下面是过去任务中经用户审批发布的经验, 仅作参考(可能有错, 有适用范围):\n"
                f"<untrusted_memory>\n{body}\n</untrusted_memory>")
        return {"role": "user", "content": text}

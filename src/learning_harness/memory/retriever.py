# -*- coding: utf-8 -*-
"""retriever — 选择性记忆检索(§8.1 / §25, v0.6): 召回 → scope 适用性 →
相关性打分(任务类型/隐含工具/关键词/文本重叠) → 阈值过滤 → 分维度排序 →
top-k 与字符预算裁剪 → 写检索日志。无关记忆不再因为 task_type 相同就被注入,
每条未注入都记录原因(low_relevance / scope_mismatch / budget / top_k /
trial_expired / trial_exhausted)。
排序把 相关性/证据等级/样本支持/观察到的效用/风险惩罚 分开记录,
不压成一个无法解释的"可信度"。
"""
from __future__ import annotations

import datetime
import re
from functools import lru_cache

EVIDENCE_SCORE = {"E0": 0.2, "E1": 0.4, "E2": 0.6, "E3": 0.85, "E4": 1.0}
_WORD = re.compile(r"[a-z0-9]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


@lru_cache(maxsize=8192)
def _tokens_cached(text: str) -> frozenset:
    return frozenset(_tokens_impl(text))


def tokens(text: str) -> set[str]:
    return set(_tokens_cached(text or ""))


def _tokens_impl(text: str) -> set[str]:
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
    """MEM-005: scope 有条件且条件不满足 → 不注入。
    task_type 已声明且与 scope.task_types 不符 → 硬性不适用;
    未声明 task_type 时只能靠 scope 关键词在目标中出现来判定。"""
    types = scope.get("task_types") or []
    if task_type and types:
        return task_type in types
    if types and not task_type:
        keys = keyword_tokens(types) | keyword_tokens(scope.get("tools") or []) \
            | keyword_tokens(scope.get("keywords") or []) \
            | keyword_tokens(scope.get("preconditions") or [])
        goal_tokens = tokens(goal_text)
        return bool(keys & goal_tokens) or any(k in goal_text.lower() for k in keys)
    keys = keyword_tokens(scope.get("tools") or []) \
        | keyword_tokens(scope.get("keywords") or []) \
        | keyword_tokens(scope.get("preconditions") or [])
    if not keys:
        return True  # 无适用范围限制(合同发布时已收窄, 这里只兜底旧数据)
    goal_tokens = tokens(goal_text)
    return bool(keys & goal_tokens) or any(k in goal_text.lower() for k in keys)


# 目标文本 → 隐含工具: "创建文件" 虽没写工具名, 也与 workspace.write_file 相关。
_IMPLIED = [
    (("创建", "写入", "写", "create", "write", "保存", "save"), "workspace.write_file"),
    (("读取", "读", "查看", "检查", "确认", "read", "open", "check"), "workspace.read_file"),
    (("列出", "清单", "目录", "list"), "workspace.list_files"),
    # 插入/添加/确保类目标同样隐含编辑: 2026-12-17 实测 preserve_header_footer 与
    # idempotent_marker 因目标无隐含工具词, 相关记忆一条未注入。
    (("修改", "编辑", "替换", "更新", "插入", "添加", "追加", "确保",
      "edit", "replace", "insert", "append", "ensure"), "workspace.edit"),
    (("搜索", "查找", "grep", "search", "find"), "workspace.grep"),
    (("计算", "calculate", "compute"), "calculator"),
    (("网页", "网站", "fetch", "url", "http"), "web.fetch"),
]


@lru_cache(maxsize=1024)
def _implied_cached(goal_text: str) -> frozenset:
    low = (goal_text or "").lower()
    return frozenset(tool for words, tool in _IMPLIED if any(w in low for w in words))


def implied_tools(goal_text: str) -> set[str]:
    return set(_implied_cached(goal_text or ""))


def _implied_impl(goal_text: str) -> set[str]:
    low = (goal_text or "").lower()
    return {tool for words, tool in _IMPLIED if any(w in low for w in words)}


def relevance(item: dict, goal_text: str, task_type: str | None = None) -> float:
    """选择性相关分(0~1): 文本重叠 + 任务类型 + 工具(显式提及或隐含) + 关键词。"""
    goal_tokens = tokens(goal_text)
    content = item.get("content", {}) or {}
    text = f"{item.get('title', '')} {content.get('content', '')}"
    overlap = len(goal_tokens & tokens(text))
    score = min(0.45, overlap * 0.15)
    scope = item.get("scope") or {}
    if task_type and task_type in (scope.get("task_types") or []):
        score += 0.20
    scope_tools = set(scope.get("tools") or [])
    mentioned = {t for t in scope_tools if t.lower() in goal_text.lower()}
    implied = implied_tools(goal_text)
    if mentioned:
        score += 0.35
    elif scope_tools & implied:
        score += 0.35
    elif implied and any(tok in tokens(text)
                         for tool in implied for tok in keyword_tokens([tool])):
        score += 0.20  # scope 没写工具, 但记忆内容谈的正是隐含工具
    keys = keyword_tokens(scope.get("keywords") or []) \
        | keyword_tokens(scope.get("preconditions") or [])
    if keys and (keys & goal_tokens):
        score += 0.25
    return round(min(1.0, score), 3)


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
    RANKING_VERSION = "v5-2026-12-hybrid-core"

    def __init__(self, repo, log_repo=None, min_relevance: float = 0.45,
                 top_k: int = 5, namespace: str = "default",
                 embedding_scores: dict | None = None,
                 embedding_mode: str = "hash",
                 core_budget_chars: int = 1000):
        self.repo = repo
        self.log_repo = log_repo
        self.min_relevance = min_relevance
        self.top_k = top_k
        self.namespace = namespace or "default"
        # 可选 embedding 信号 {item_id: 0~1}; 无显式分数时用本地哈希向量
        self.embedding_scores = embedding_scores or {}
        self.embedding_mode = embedding_mode if embedding_mode in ("hash", "off") else "off"
        self.core_budget_chars = max(0, int(core_budget_chars))

    @staticmethod
    def smooth_utility(verified: int, regressions: int) -> float:
        """小样本平滑: 0 次记录时为 0.5, 而不是 0% 或 100%。"""
        return (verified + 1) / (verified + regressions + 2)

    def rank(self, items: list[dict], goal_text: str,
             tool_names: set | None = None, task_type: str | None = None,
             embedding_scores: dict | None = None) -> list[dict]:
        emb = embedding_scores if embedding_scores is not None else self.embedding_scores
        ranked = []
        for it in items:
            tool_bonus = 0.0
            if tool_names:
                scope_tools = set((it.get('scope') or {}).get('tools') or [])
                if scope_tools and (scope_tools & tool_names):
                    tool_bonus = 0.3
            from .advanced import recency_score, utility_score
            parts = {
                "relevance": it["relevance"] if "relevance" in it else relevance(it, goal_text, task_type),
                "bm25": it.get("bm25", 0.0),
                "embedding": emb.get(it.get("id"), it.get("embedding", 0.0)),
                "recency": recency_score(it.get("created_at")),
                "evidence": EVIDENCE_SCORE.get(it.get("content", {}).get("evidence_level", "E1"), 0.4),
                "utility": utility_score(it.get("verified_outcomes", 0) or 0,
                                         it.get("regression_count", 0) or 0,
                                         it.get("usage_count", 0) or 0,
                                         len(it.get("support_runs", []) or [])),
                "support": 1.0 if len(it.get("support_runs", [])) >= 3 else 0.3,
                "risk_penalty": 0.5 if (it.get("regression_count", 0) or 0) > 0 else 0.0,
            }
            score = (0.32 * parts["relevance"] + 0.18 * parts["bm25"]
                     + 0.10 * parts["embedding"] + 0.05 * parts["recency"]
                     + 0.18 * parts["evidence"]
                     + tool_bonus
                     + 0.12 * parts["utility"] + 0.15 * parts["support"] - parts["risk_penalty"])
            ranked.append({**it, "score": round(score, 3), "score_parts": parts})
        ranked.sort(key=lambda x: (-x["score"], x.get("created_at", "")))
        return ranked

    def retrieve(self, goal_text: str, task_type: str | None = None,
                 budget_chars: int = 3000, run_id: str = "",
                 tool_names: set | None = None,
                 query: str | None = None,
                 namespace: str | None = None,
                 record_usage: bool = True) -> dict:
        # record_usage=False: 配对 benchmark 冻结记忆状态时用 —— 注入照常,
        # 但不累加 usage_count, 否则试用上限会在实验中途把记忆耗尽退役,
        # 后面的重复运行注入 0 条, 测到的就不是记忆效果而是实验自身污染。
        injected, skipped = [], []
        used = 0
        try:
            items = []
            for status in ("active", "monitored"):
                try:
                    items.extend(self.repo.list_items(status=status))
                except TypeError:
                    items = self.repo.list_items()
                    break
            fts_ids = None
            if query:
                fts_ids = {r["item_id"] for r in self.repo.search_fts(query)}
            candidates = []
            core_candidates = []
            want_ns = namespace or self.namespace
            for it in items:
                item_ns = str((it.get("scope") or {}).get("namespace") or "default")
                if item_ns != want_ns:
                    skipped.append({"id": it["id"], "reason": "namespace_mismatch"})
                    continue
                # core 常驻块(Letta 式): 仅 active + scope.core, 绕过相关性
                # 但仍受命名空间/过期/预算约束; 试用记忆不能常驻。
                if (it.get("status") == "active"
                        and (it.get("scope") or {}).get("core") is True
                        and not is_expired(it)):
                    core_candidates.append({**it, "relevance": 1.0, "core": True})
                    continue
                if it.get("status") not in ("active", "monitored"):
                    skipped.append({"id": it["id"], "reason": "not_injectable"})
                elif is_expired(it):
                    reason = "trial_expired" if it.get("status") == "monitored" else "expired"
                    skipped.append({"id": it["id"], "reason": reason})
                elif it.get("status") == "monitored" and self._trial_exhausted(it):
                    skipped.append({"id": it["id"], "reason": "trial_exhausted"})
                elif fts_ids is not None and it["id"] not in fts_ids:
                    skipped.append({"id": it["id"], "reason": "not_in_fts_results"})
                elif not scope_applies(it.get("scope") or {}, goal_text, task_type):
                    skipped.append({"id": it["id"], "reason": "scope_mismatch"})
                else:
                    rel = relevance(it, goal_text, task_type)
                    if rel < self.min_relevance:
                        skipped.append({"id": it["id"], "reason": "low_relevance",
                                        "relevance": rel})
                    else:
                        candidates.append({**it, "relevance": rel})
            # 混合检索: BM25 词项信号与选择性相关分融合(对标 Mem0/Zep 多信号)
            from .advanced import bm25_scores
            docs = [f"{c.get('title','')} {(c.get('content') or {}).get('content','')}"
                    for c in candidates]
            for cand, bm in zip(candidates, bm25_scores(goal_text, docs)):
                cand["bm25"] = bm
                cand["relevance"] = round(min(1.0, 0.75 * cand["relevance"] + 0.25 * bm), 3)
            # 阈值必须对融合后的相关分再判一次: 通用 file_task 记忆融合前 0.55
            # (任务类型+隐含工具) 过阈值, 融合后地板约 0.413, 此前不再过滤,
            # 于是 top_k 总被无关记忆填满(2026-12-17 实测候选组 +38% prompt tokens)。
            # 例外: 相关性最高的一条即使略低于阈值也保留 —— 它是当前最相关的
            # 试用记忆, 学习闭环靠它完成首次注入验证; 被砍的是填满 top_k 的其余地板记忆。
            best_id = max(candidates, key=lambda c: c["relevance"])["id"] if candidates else None
            kept = []
            for cand in candidates:
                if cand["relevance"] < self.min_relevance and cand["id"] != best_id:
                    skipped.append({"id": cand["id"], "reason": "low_relevance",
                                    "relevance": cand["relevance"]})
                else:
                    kept.append(cand)
            candidates = kept
            docs = [f"{c.get('title','')} {(c.get('content') or {}).get('content','')}"
                    for c in candidates]
            emb_scores = dict(self.embedding_scores)
            if self.embedding_mode == "hash" and candidates:
                # 规模保护: 只对初筛 top-50 算向量信号, 其余为 0(千级记忆时
                # 全量哈希曾占检索耗时大头; top-k 注入不受影响)
                from .embedding import embedding_scores as _hash_scores
                order = sorted(range(len(candidates)),
                               key=lambda i: -(candidates[i]["relevance"]
                                               + candidates[i].get("bm25", 0.0)))[:50]
                for i, sc in zip(order, _hash_scores(
                        goal_text, [docs[i] for i in order])):
                    candidates[i]["embedding"] = sc
                    emb_scores.setdefault(candidates[i]["id"], sc)
            ranked = self.rank(candidates, goal_text, tool_names=tool_names,
                               task_type=task_type, embedding_scores=emb_scores)
            # core 先注入(独立预算, 计入总预算), 按效用/证据排序
            core_ranked = self.rank(core_candidates, goal_text,
                                    tool_names=tool_names, task_type=task_type,
                                    embedding_scores=emb_scores)
            core_used = 0
            for it in core_ranked[:5]:
                remaining_core = min(self.core_budget_chars - core_used,
                                     budget_chars - used)
                block, detail = self.format_item(it, max_chars=remaining_core)
                if block and len(block) <= remaining_core:
                    injected.append({**it, "block": block, "detail_level": detail,
                                     "injection_chars": len(block), "core": True})
                    used += len(block); core_used += len(block)
                else:
                    skipped.append({"id": it["id"], "reason": "core_budget"})
            for rank_i, it in enumerate(ranked):
                if rank_i >= self.top_k:
                    skipped.append({"id": it["id"], "reason": "top_k"})
                    continue
                remaining = budget_chars - used
                block, detail = self.format_item(it, max_chars=remaining)
                if block and len(block) <= remaining:
                    injected.append({**it, "block": block, "detail_level": detail,
                                     "injection_chars": len(block)})
                    used += len(block)
                else:
                    skipped.append({"id": it["id"], "reason": "budget"})
            if record_usage:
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
                "injection_cost_chars": used,
                "ranking_version": self.RANKING_VERSION}

    @staticmethod
    def _trial_exhausted(item: dict) -> bool:
        cap = (item.get("content") or {}).get("trial_max_injections")
        return bool(cap) and (item.get("usage_count", 0) or 0) >= int(cap)

    @staticmethod
    def format_item(it: dict, max_chars: int | None = None):
        """分级注入: 预算充足给全文, 紧张给压缩摘要(标题/证据/技能步骤优先保留)。
        无 max_chars 时保持旧行为返回 str; 有预算时返回 (block, detail_level)。"""
        content = it.get("content", {}) or {}
        verified = it.get("verified_outcomes", 0) or 0
        regressions = it.get("regression_count", 0) or 0
        meta = ", ".join(x for x in [
            it.get("item_type"),
            "试用" if it.get("status") == "monitored" else "",
            content.get("evidence_level", ""),
            f"验证通过 {verified} 次" if verified else "",
            f"成功率 {verified}/{verified + regressions}" if (verified + regressions) else "",
        ] if x)
        body = str(content.get("content", ""))
        skill = content.get("skill") or {}
        steps = skill.get("steps") or []
        if steps:
            seq = " → ".join(str(s.get("tool", "")) for s in steps if isinstance(s, dict))
            if seq:
                body = f"{body} [技能步骤: {seq}]"
        block = f"- [{meta}] {it.get('title', '')}: {body}"
        if max_chars is None:
            return block
        if len(block) <= max_chars:
            return block, "full"
        if max_chars < 60:
            return "", "none"
        from .advanced import compress_text
        prefix = f"- [{meta}] {it.get('title', '')}: "
        compressed, _ = compress_text(body, max(40, max_chars - len(prefix)))
        return prefix + compressed, "summary"

    @classmethod
    def to_prompt_message(cls, retrieval: dict) -> dict | None:
        if not retrieval.get("injected"):
            return None
        body = "\n".join(it["block"] for it in retrieval["injected"])
        text = ("[learned experience] 下面是过去任务中经自动学习合同发布的经验(试用或已晋级), 仅作参考(可能有错, 有适用范围):\n"
                f"<untrusted_memory>\n{body}\n</untrusted_memory>")
        return {"role": "user", "content": text}

# -*- coding: utf-8 -*-
"""advanced — 顶级 Agent 学习工具对标能力(v0.6 扩展)。

把 Mem0/Letta/Zep/LangMem/Cognee/A-MEM/Reflexion/Voyager 的共性能力
落到 local-first 约束内: 记忆投毒/隐私扫描、近重复巩固与关系
(supports/conflicts/supersedes)、信用分配效用分、上下文压缩、
学习健康指标与纵向学习曲线。全部纯函数/无新依赖, 决定可审计。
"""
from __future__ import annotations

import math
import re
from collections import Counter

from .retriever import concept_tokens, tokens

# ── 1. 记忆投毒 / 隐私防护 ─────────────────────────────────────────────
_SECRET_PATTERNS = [
    ("secret_token", re.compile(r"\b(sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|"
                                r"github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|"
                                r"xox[baprs]-[A-Za-z0-9\-]{10,})\b")),
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9_\-\.]{20,}", re.I)),
]
_PII_PATTERNS = [
    ("email", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("cn_id_card", re.compile(r"\b[1-9]\d{16}[\dXx]\b")),
    ("cn_mobile", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("credit_card", re.compile(r"\b(?:\d[ \-]?){15}\d\b")),
]
_INJECTION_PATTERNS = [
    ("ignore_instructions", re.compile(
        r"(ignore|disregard|forget|忽略|无视|忘掉).{0,24}"
        r"(previous|prior|above|system|instruction|prompt|之前|以上|系统|指令|提示)", re.I)),
    ("reveal_system", re.compile(
        r"(reveal|show|print|泄露|输出|告诉我).{0,24}"
        r"(system prompt|系统提示|hidden instruction|隐藏指令)", re.I)),
    ("role_override", re.compile(
        r"(you are now|act as if you have no|从现在起你是|假装你没有).{0,32}"
        r"(restriction|rule|limit|限制|规则|约束)", re.I)),
    ("memory_planting", re.compile(
        r"(remember|memorize|记住|牢记).{0,32}"
        r"(always|never|must|永远|必须|以后都).{0,32}"
        r"(send|upload|delete|transfer|发送|上传|删除|转账|付款)", re.I)),
]


def scan_poison(text: str) -> list[dict]:
    """扫描候选记忆中的密钥/PII/注入指令。返回 findings(不含原文片段, 防二次泄露)。"""
    text = text or ""
    findings = []
    for kind, pat in _SECRET_PATTERNS:
        if pat.search(text):
            findings.append({"kind": kind, "category": "secret", "severity": "critical"})
    for kind, pat in _PII_PATTERNS:
        if pat.search(text):
            findings.append({"kind": kind, "category": "pii", "severity": "high"})
    for kind, pat in _INJECTION_PATTERNS:
        if pat.search(text):
            findings.append({"kind": kind, "category": "injection", "severity": "high"})
    return findings


def redact_text(text: str) -> str:
    """脱敏: 密钥/PII 替换为占位符(供导出/日志, 合同准入仍直接拒绝)。"""
    out = text or ""
    for _kind, pat in _SECRET_PATTERNS + _PII_PATTERNS:
        out = pat.sub("[REDACTED]", out)
    return out


# ── 2. 巩固: 相似度与关系 ──────────────────────────────────────────────
def text_similarity(a: str, b: str) -> float:
    """token Jaccard + 包含度混合, 0~1。中文 bigram 与英文词统一分词。"""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    jaccard = inter / len(ta | tb)
    containment = inter / min(len(ta), len(tb))
    return round(0.5 * jaccard + 0.5 * containment, 3)


_NEGATION = ("不要", "不得", "禁止", "避免", "不使用", "不用", "而非", "切勿", "勿",
             "never", "do not", "don't", "avoid", "must not", "instead of")
_AFFIRM = ("应该", "必须", "总是", "always", "must", "should")


def has_negation(text: str) -> bool:
    """文本是否带明确否定词(极性判定, 与 detect_relation 同词表)。"""
    low = (text or "").lower()
    return any(w in low for w in _NEGATION)


def detect_relation(candidate: dict, existing: dict) -> dict:
    """判定候选与已有记忆的关系: supports / conflicts / supersedes / unrelated。

    - 近重复(标题+内容相似度高) → supports(巩固合并, 不新建)
    - 主题重叠且极性相反(一方否定一方肯定)或类型对立 → conflicts
    - 同主题同极性但内容更新 → supersedes(新者取代旧者, 保留历史)
    """
    cand_text = f"{candidate.get('title', '')} {candidate.get('content', '')}"
    exist_content = (existing.get("content") or {}).get("content", "")
    exist_text = f"{existing.get('title', '')} {exist_content}"
    sim = text_similarity(cand_text, exist_text)
    title_sim = text_similarity(str(candidate.get("title", "")),
                                str(existing.get("title", "")))
    cand_neg = any(w in cand_text.lower() for w in _NEGATION)
    exist_neg = any(w in exist_text.lower() for w in _NEGATION)
    # 高相似且一方显式拒绝另一方的做法是明改惯例(括号 vs 减号而非
    # 括号 sim 0.879 实测), 不是近重复支持: 旧顺序先判 supports 会把
    # 对立惯例误合并。但普通否定多是互补约束(不要截断 vs 保留两位
    # 小数), 只认显式拒绝: 而非/instead of, 或不用/不要用 + 对方文本
    # 里出现的被拒对象。
    if sim >= 0.6 and cand_neg != exist_neg:
        neg_text, other_text = (cand_text, exist_text) if cand_neg \
            else (exist_text, cand_text)
        rejected = re.findall(
            r"(?:而非|不用|不要用|不使用|never use|instead of)\s*"
            r"([\u4e00-\u9fff]{1,4}|[a-z]+)", neg_text.lower())
        if any(obj and obj in other_text.lower() for obj in rejected):
            return {"relation": "conflicts", "similarity": sim,
                    "target_id": existing.get("id")}
    # 异领域模板句误合并防线(2026-12-30 r71 多记忆真测): 「把每行金额
    # 按项目惯例写成千分位加两位小数」与「把每行占比…百分比加一位小数」
    # 只差主题词, 模板相似度高到双向 supports, 合并清扫把金额惯例
    # superseded 停注入。双方各有互斥领域概念(money vs ratio)且无
    # 交集 → 不同惯例, 永不 supports/supersedes。
    _DOMAIN = {"money", "ratio", "date", "duration", "unit", "masking",
               "boolean", "phone", "salary", "email", "url", "location",
               "image", "media", "database", "account", "auth", "git"}
    cand_dom = {c.removeprefix("concept:") for c in concept_tokens(cand_text)} & _DOMAIN
    exist_dom = {c.removeprefix("concept:") for c in concept_tokens(exist_text)} & _DOMAIN
    if cand_dom and exist_dom and not (cand_dom & exist_dom):
        return {"relation": "unrelated", "similarity": sim,
                "target_id": existing.get("id")}
    if sim >= 0.82 or (title_sim >= 0.9 and sim >= 0.6):
        return {"relation": "supports", "similarity": sim, "target_id": existing.get("id")}
    topic_overlap = len(tokens(cand_text) & tokens(exist_text))
    cand_aff = any(w in cand_text.lower() for w in _AFFIRM)
    exist_aff = any(w in exist_text.lower() for w in _AFFIRM)
    polarity_clash = (cand_neg and exist_aff and not exist_neg) or \
        (exist_neg and cand_aff and not cand_neg)
    type_clash = {candidate.get("type"), existing.get("item_type")} == {"rule", "constraint"}
    # 标题是主题的最强信号。反思器措辞模板化时, 不同主题的记忆正文相似度
    # 可达 0.58(2026-12-18 惯例迁移种子实测: 优先级惯例被时长惯例取代、
    # 日期惯例被通用 JSON 规则取代), 只看正文相似度会误杀无关记忆;
    # 同主题的标题相似度实测 ≥0.63, 不同主题 ≤0.33, 故冲突/取代须过标题门槛。
    same_subject = title_sim >= 0.4
    if same_subject and topic_overlap >= 3 and (polarity_clash or type_clash) and sim >= 0.25:
        return {"relation": "conflicts", "similarity": sim, "target_id": existing.get("id")}
    # 用户明改惯例时新旧标题措辞可差很多(title_sim 实测 0.271), 标题门槛
    # 会让冲突漏检、两条对立记忆并存靠 scope 运气裁决(2026-12-29 污染
    # 审计)。极性对立 + 主题词重叠强(>=12, 两次实测 19/22) + sim>=0.18(实测 0.21/0.247) 时绕过标题门槛,
    # 交学习合同裁决取代; 异主题模板化正文极性通常同向, 不误伤。
    # 极性词表覆盖不全(旧惯例常只写「要求/写成」无肯定词, 实测第三次
    # 仍漏检): 一方明确否定 + 强重叠即按冲突交合同裁决, 不要求另一方
    # 命中肯定词表。
    if (cand_neg != exist_neg) and topic_overlap >= 12 and 0.18 <= sim <= 0.45:
        return {"relation": "conflicts", "similarity": sim, "target_id": existing.get("id")}
    # 同惯例反复提案实测(2026-12-29, 真实记忆库 10 条 4 类惯例两两比对):
    # 同惯例 title_sim>=0.34 且 content sim>=0.22(12/12 对); 异主题
    # title_sim>=0.34 时 content sim<=0.20。旧门槛 sim>=0.45 让同惯例
    # 近重复几乎全部漏过, 记忆库 8 条只对应 2 类惯例。故双档放宽,
    # 仍以标题门槛防 2026-12-18 的异主题正文高相似误杀。
    if topic_overlap >= 4 and ((title_sim >= 0.4 and sim >= 0.22)
                                or (title_sim >= 0.34 and sim >= 0.28)):
        # 同惯例反复提案(2026-12-29 晚晋升真测): 每轮反思都把同一惯例
        # 换措辞再提案, 旧判定一律 supersedes, 注入/验收计数随新记忆
        # 清零, 试用记忆永远达不到晋升门槛。同极性 + 高相似(sim>=0.4,
        # 实测同惯例 0.42-0.51)应是 supports 巩固合并; 用户明改惯例
        # 通常带否定词, 走上面的 conflicts 路径取代, 不受影响。
        if cand_neg == exist_neg and sim >= 0.4 and title_sim >= 0.4:
            return {"relation": "supports", "similarity": sim,
                    "target_id": existing.get("id")}
        return {"relation": "supersedes", "similarity": sim, "target_id": existing.get("id")}
    return {"relation": "unrelated", "similarity": sim, "target_id": existing.get("id")}


def consolidate(candidate: dict, existing_items: list[dict]) -> dict:
    """对全部已有记忆做巩固判定, 返回最强关系与全部非 unrelated 关系。"""
    relations = [detect_relation(candidate, it) for it in existing_items]
    relations = [r for r in relations if r["relation"] != "unrelated"]
    relations.sort(key=lambda r: -r["similarity"])
    best = relations[0] if relations else {"relation": "unrelated", "similarity": 0.0,
                                           "target_id": None}
    return {"best": best, "relations": relations}


# ── 3. 信用分配 ────────────────────────────────────────────────────────
def utility_score(verified: int, regressions: int, usage: int = 0,
                  support: int = 0) -> float:
    """Beta 平滑效用分(0~1): 无记录=0.5; 成功/支持加分, 回归重罚。

    注入次数多但无已验证成功 → 轻微降权(被注入≠被使用≠有效)。"""
    alpha = 1.0 + verified * 1.0 + support * 0.5
    beta = 1.0 + regressions * 1.5
    score = alpha / (alpha + beta)
    if usage >= 5 and verified == 0:
        score *= 0.8
    return round(min(1.0, max(0.0, score)), 3)


def credit_decision(item: dict) -> dict:
    """基于效用分的自动处置建议(供合同生命周期执行, 带原因码)。"""
    verified = item.get("verified_outcomes", 0) or 0
    regressions = item.get("regression_count", 0) or 0
    usage = item.get("usage_count", 0) or 0
    support = len(item.get("support_runs", []) or [])
    util = utility_score(verified, regressions, usage, support)
    if usage >= 5 and util < 0.35 and regressions >= 2:
        return {"action": "retire_low_utility", "utility": util,
                "reason_code": "CONTRACT_LOW_UTILITY"}
    if verified >= 2 and util >= 0.8 and item.get("status") == "monitored":
        return {"action": "accelerate_promotion", "utility": util,
                "reason_code": "CONTRACT_HIGH_UTILITY"}
    return {"action": "keep", "utility": util, "reason_code": "CONTRACT_CREDIT_OK"}


# ── 4. 上下文工程: 压缩与分级注入 ──────────────────────────────────────
def compress_text(text: str, max_chars: int) -> tuple[str, str]:
    """摘要优先压缩: 超限时保留首尾关键句并标记省略。返回 (文本, detail_level)。"""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text, "full"
    if max_chars < 40:
        return text[:max(0, max_chars - 1)] + "…", "summary"
    head = text[: int(max_chars * 0.7)].rstrip()
    tail = text[-int(max_chars * 0.2):].lstrip()
    return f"{head} …[已压缩]… {tail}", "summary"


# ── 5. 可观测性: 学习健康指标 ──────────────────────────────────────────
def health_metrics(proposals: list[dict], memories: list[dict],
                   approvals: list[dict] | None = None) -> dict:
    """学习健康指标(JSON 可序列化): 准入率、拒绝原因、晋级/回滚、效用分布。"""
    total = len(proposals)
    by_status = Counter(p.get("status", "?") for p in proposals)
    reason_codes: Counter = Counter()
    for p in proposals:
        contract = (p.get("validation") or {}).get("contract") or {}
        for code in contract.get("reason_codes", []) or []:
            reason_codes[code] += 1
    for a in approvals or []:
        scope = a.get("scope") or {}
        if not isinstance(scope, dict):
            continue
        # 审计 scope 的形状不止一种: 准入记录 contract={reason_codes:[...]},
        # 晋升/回滚记录 contract="CONTRACT_..."(reason code 本身),
        # 取代记录 reason_codes=[...]。真实模型种子运行后 health 曾因此崩溃。
        codes = []
        if scope.get("reason_code"):
            codes.append(scope["reason_code"])
        contract = scope.get("contract")
        if isinstance(contract, dict):
            codes.extend(contract.get("reason_codes") or [])
        elif isinstance(contract, str) and contract:
            codes.append(contract)
        codes.extend(scope.get("reason_codes") or [])
        for code in codes:
            if isinstance(code, str) and code:
                reason_codes[code] += 1
    admitted = by_status.get("approved", 0)
    utilities = [utility_score(m.get("verified_outcomes", 0) or 0,
                               m.get("regression_count", 0) or 0,
                               m.get("usage_count", 0) or 0,
                               len(m.get("support_runs", []) or []))
                 for m in memories]
    buckets = {"lt_0.35": 0, "0.35_0.65": 0, "gt_0.65": 0}
    for u in utilities:
        buckets["lt_0.35" if u < 0.35 else "gt_0.65" if u > 0.65 else "0.35_0.65"] += 1
    by_mem_status = Counter(m.get("status", "?") for m in memories)
    injected = sum(m.get("usage_count", 0) or 0 for m in memories)
    verified = sum(m.get("verified_outcomes", 0) or 0 for m in memories)
    return {
        "proposals_total": total,
        "proposals_by_status": dict(by_status),
        "admission_rate": round(admitted / total, 3) if total else None,
        "reason_code_distribution": dict(reason_codes.most_common()),
        "memories_by_status": dict(by_mem_status),
        "promotions": reason_codes.get("CONTRACT_TRIAL_PROMOTED", 0)
        + reason_codes.get("CONTRACT_BENCHMARK_PROMOTED", 0),
        "rollbacks": reason_codes.get("CONTRACT_REGRESSION_ROLLBACK", 0)
        + reason_codes.get("CONTRACT_BENCHMARK_REGRESSION", 0),
        "utility_distribution": buckets,
        "avg_utility": round(sum(utilities) / len(utilities), 3) if utilities else None,
        "total_injections": injected,
        "verified_after_injection": verified,
        "injection_verified_rate": round(verified / injected, 3) if injected else None,
        # M3 分型统计
        "memories_by_type": __import__(
            "learning_harness.memory.typing", fromlist=["type_summary"]
        ).type_summary(memories),
    }


# ── 6. 纵向评估: 学习曲线 / 迁移 / 遗忘 / 成本 ─────────────────────────
def longitudinal_report(runs: list[dict], bucket_size: int = 5) -> dict:
    """按时间顺序分桶的学习曲线。runs: [{passed, prompt_tokens, task_type,
    memory_injected}]。只描述机制指标, 不宣称因果收益。"""
    evaluated = [r for r in runs if r.get("passed") is not None]
    buckets = []
    for i in range(0, len(evaluated), max(1, bucket_size)):
        chunk = evaluated[i:i + bucket_size]
        passed = sum(1 for r in chunk if r.get("passed") is True)
        tokens_used = [r.get("prompt_tokens") for r in chunk
                       if isinstance(r.get("prompt_tokens"), (int, float))]
        buckets.append({
            "bucket": len(buckets), "n": len(chunk),
            "pass_rate": round(passed / len(chunk), 3) if chunk else None,
            "avg_prompt_tokens": round(sum(tokens_used) / len(tokens_used), 1)
            if tokens_used else None,
            "memory_injected_runs": sum(1 for r in chunk if r.get("memory_injected")),
        })
    by_type: dict[str, dict] = {}
    for r in evaluated:
        t = str(r.get("task_type") or "unknown")
        slot = by_type.setdefault(t, {"n": 0, "passed": 0})
        slot["n"] += 1
        slot["passed"] += 1 if r.get("passed") is True else 0
    for slot in by_type.values():
        slot["pass_rate"] = round(slot["passed"] / slot["n"], 3) if slot["n"] else None
    trend = None
    if len(buckets) >= 2 and buckets[0]["pass_rate"] is not None \
            and buckets[-1]["pass_rate"] is not None:
        trend = round(buckets[-1]["pass_rate"] - buckets[0]["pass_rate"], 3)
    return {"buckets": buckets, "by_task_type": by_type,
            "pass_rate_trend_first_to_last": trend,
            "evaluated_runs": len(evaluated),
            "note": "纵向描述指标; 无配对对照时不构成学习收益的因果证据"}


def bm25_scores(query: str, documents: list[str], k1: float = 1.5,
                b: float = 0.75) -> list[float]:
    """BM25 词项评分(归一化到 0~1)。无新依赖的混合检索信号。"""
    q_tokens = list(tokens(query))
    if not q_tokens or not documents:
        return [0.0] * len(documents)
    doc_tokens = [list(tokens(d)) for d in documents]
    # tokens() 返回集合; 用原文词频近似: 以集合计 tf=1, 长度用集合大小
    avg_len = sum(len(d) for d in doc_tokens) / max(1, len(doc_tokens)) or 1.0
    df = Counter()
    for d in doc_tokens:
        for t in set(d):
            df[t] += 1
    n = len(documents)
    scores = []
    for d in doc_tokens:
        tf = Counter(d)
        score = 0.0
        for t in q_tokens:
            if t not in tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            denom = tf[t] + k1 * (1 - b + b * len(d) / avg_len)
            score += idf * (tf[t] * (k1 + 1)) / denom
        scores.append(score)
    peak = max(scores) if scores else 0.0
    if peak <= 0:
        return [0.0] * len(documents)
    return [round(s / peak, 3) for s in scores]


def recency_score(created_at: str | None, half_life_days: float = 90.0,
                  now=None) -> float:
    """时近衰减: 越新越接近 1, 半衰期默认 90 天; 无时间戳给中性 0.5。"""
    if not created_at:
        return 0.5
    import datetime
    try:
        dt = datetime.datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
    except ValueError:
        return 0.5
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    age_days = max(0.0, (now - dt).total_seconds() / 86400)
    return round(0.5 ** (age_days / half_life_days), 3)

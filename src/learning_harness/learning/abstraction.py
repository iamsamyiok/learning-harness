# -*- coding: utf-8 -*-
"""abstraction — 合并抽象(M4): 多条具体记忆归纳为一条通用规则。

确定性聚类(无模型调用): 按共享主题词/双语概念把 active/monitored 记忆
分组, 每组 ≥2 条且共享主题足够时合成一条 convention 候选, 关系
supports(成员支持通用规则)/conflicts(极性冲突成员)/supersedes
(可选: 通用规则取代成员)全部记录。候选仍走自动学习合同准入,
不绕过治理; 成员默认保留, 只有显式 supersede 时才失效且可恢复。
"""
from __future__ import annotations

from collections import Counter

from ..memory.advanced import detect_relation
from ..memory.retriever import subject_terms
from ..memory.typing import canonical_type


def _text(item: dict) -> str:
    return f"{item.get('title', '')} {(item.get('content') or {}).get('content', '')}"


def cluster_memories(memories: list[dict], min_size: int = 2,
                     min_shared: int = 2) -> list[dict]:
    """贪心聚类: 共享主题词 ≥ min_shared 的记忆并入同一簇(同命名空间)。"""
    pool = [m for m in memories or []
            if m.get("status") in ("active", "monitored")]
    terms = {m["id"]: subject_terms(_text(m)) for m in pool}
    used: set[str] = set()
    clusters = []
    for m in pool:
        if m["id"] in used:
            continue
        group = [m]
        shared = set(terms[m["id"]])
        for other in pool:
            if other["id"] == m["id"] or other["id"] in used:
                continue
            ns_a = str((m.get("scope") or {}).get("namespace") or "default")
            ns_b = str((other.get("scope") or {}).get("namespace") or "default")
            if ns_a != ns_b:
                continue
            common = shared & terms[other["id"]]
            if len(common) >= min_shared:
                group.append(other)
                shared = common
        if len(group) >= min_size:
            used.update(g["id"] for g in group)
            clusters.append({"members": group,
                             "shared_terms": sorted(shared)})
    return clusters


def synthesize_candidate(cluster: dict) -> dict:
    """由一簇记忆合成通用规则候选(合同准入的输入形状)。"""
    members = cluster["members"]
    shared = [t for t in cluster["shared_terms"]
              if not t.startswith("concept:")][:6]
    concepts = [t.split(":", 1)[1] for t in cluster["shared_terms"]
                if t.startswith("concept:")]
    keywords: list[str] = []
    task_types: Counter = Counter()
    for m in members:
        scope = m.get("scope") or {}
        for k in scope.get("keywords") or []:
            if str(k) not in keywords:
                keywords.append(str(k))
        task_types.update(scope.get("task_types") or [])
    for t in shared:
        if t not in keywords:
            keywords.append(t)
    lines = [f"- {m.get('title', '')}: "
             f"{(m.get('content') or {}).get('content', '')}" for m in members]
    topic = "、".join(shared[:3] or concepts[:3] or ["通用"])
    types = Counter(canonical_type(item=m) for m in members)
    return {
        "type": "convention",
        "title": f"通用规则({topic}): 由 {len(members)} 条记忆归纳",
        "content": ("以下具体经验共享同一主题, 归纳为通用规则, "
                    "适用时优先遵循本条:\n" + "\n".join(lines)),
        "scope": {"keywords": keywords[:16],
                  **({"task_types": [task_types.most_common(1)[0][0]]}
                     if task_types else {}),
                  "namespace": str((members[0].get("scope") or {})
                                   .get("namespace") or "default")},
        "evidence_refs": [m["id"] for m in members],
        "counterexamples": [],
        "evidence_level": "E1",
        "abstraction": {"member_ids": [m["id"] for m in members],
                        "shared_terms": cluster["shared_terms"],
                        "member_types": dict(types)},
    }


def relations_for(candidate: dict, members: list[dict],
                  supersede: bool = False) -> list[dict]:
    """通用规则与成员的关系: 默认 supports; 极性冲突记 conflicts;
    supersede=True 时非冲突成员记 supersedes。"""
    out = []
    for m in members:
        rel = detect_relation(
            {"title": candidate["title"], "content": candidate["content"],
             "type": candidate["type"]}, m)
        relation = "supports"
        if rel["relation"] == "conflicts":
            relation = "conflicts"
        elif supersede:
            relation = "supersedes"
        out.append({"relation": relation, "target_id": m["id"],
                    "similarity": rel["similarity"]})
    return out


def abstract_candidates(memories: list[dict], supersede: bool = False,
                        min_size: int = 2) -> list[dict]:
    """全部簇 → [{candidate, relations, member_ids}](纯函数, 不写库)。"""
    out = []
    for cluster in cluster_memories(memories, min_size=min_size):
        cand = synthesize_candidate(cluster)
        out.append({"candidate": cand,
                    "relations": relations_for(cand, cluster["members"],
                                               supersede=supersede),
                    "member_ids": [m["id"] for m in cluster["members"]]})
    return out

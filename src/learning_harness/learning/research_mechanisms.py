"""新研究机制吸收: 借思想不借代码, 全部经现有学习合同治理。

1. ACE playbook: 条目级 delta 增量更新, helpful/harmful 计数,
   确定性合并防崩塌(不整段重写), Generator/Reflector/Curator 分工。
2. GEPA: 策略/提示候选多目标 Pareto 前沿(成功率/成本/步数),
   反思诊断信用分配, 遗传变异组合(参数交叉+限幅)。
3. A-MEM Zettelkasten: 原子笔记(关键词/标签/上下文), 自动链接,
   新记忆触发邻居演化建议(只产候选, 经合同, 不直接改写)。
4. Hindsight 四网络: 世界事实/经历/实体摘要/信念分开,
   retain/recall/reflect, 信念带置信度可被证据更新。
5. AWM 工作流归纳: 成功轨迹归纳参数化例程, 变量槽抽象,
   在线流式归纳(增量合并同类例程)。
纯函数/轻状态, 不执行模型生成代码, 不宣称效果。
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

# ---------- 1. ACE playbook ----------

def playbook_apply(playbook: list[dict], deltas: list[dict],
                   max_entries: int = 200) -> dict:
    """条目级 delta 合并: add/update/remove/feedback, 确定性, 防崩塌。

    防崩塌: 单次删除比例上限 25%, 超出部分忽略并报告; 重复 id 更新
    而非追加; 空内容拒绝。返回新 playbook 与合并报告, 不改入参。
    """
    entries = {e["id"]: dict(e) for e in playbook if e.get("id")}
    order = [e["id"] for e in playbook if e.get("id")]
    report = {"added": 0, "updated": 0, "removed": 0, "feedback": 0,
              "rejected": 0, "collapse_guard": 0}
    remove_budget = max(1, int(len(entries) * 0.25)) if entries else 0
    for d in deltas or []:
        op = d.get("op")
        eid = str(d.get("id") or "")
        if op == "add":
            content = str(d.get("content") or "").strip()
            if not content:
                report["rejected"] += 1
                continue
            eid = eid or hashlib.sha1(content.encode()).hexdigest()[:12]
            if eid in entries:
                entries[eid]["content"] = content
                report["updated"] += 1
            else:
                entries[eid] = {"id": eid, "content": content,
                                "helpful": 0, "harmful": 0,
                                "source": d.get("source", "curator")}
                order.append(eid)
                report["added"] += 1
        elif op == "update" and eid in entries:
            content = str(d.get("content") or "").strip()
            if not content:
                report["rejected"] += 1
                continue
            entries[eid]["content"] = content
            report["updated"] += 1
        elif op == "remove" and eid in entries:
            if report["removed"] >= remove_budget and len(entries) > 4:
                report["collapse_guard"] += 1
                continue
            del entries[eid]
            order.remove(eid)
            report["removed"] += 1
        elif op == "feedback" and eid in entries:
            key = "helpful" if d.get("helpful") else "harmful"
            entries[eid][key] = int(entries[eid].get(key, 0)) + 1
            report["feedback"] += 1
        else:
            report["rejected"] += 1
    out = [entries[i] for i in order if i in entries]
    # 超限时按净收益淘汰, 但保留至少一半防崩塌
    if len(out) > max_entries:
        ranked = sorted(out, key=lambda e: -(e.get("helpful", 0)
                                             - e.get("harmful", 0)))
        keep = {e["id"] for e in ranked[:max_entries]}
        out = [e for e in out if e["id"] in keep]
    return {"playbook": out, "report": report}


def playbook_roles(trajectory: dict) -> dict:
    """Generator/Reflector/Curator 分工的确定性骨架。

    Generator 产出已发生; Reflector 从成败提 delta 建议;
    Curator 只做确定性合并(见 playbook_apply), 不自由重写。
    """
    deltas = []
    for step in trajectory.get("steps") or []:
        lesson = str(step.get("lesson") or "").strip()
        if lesson:
            deltas.append({"op": "add", "content": lesson,
                           "source": "reflector"})
        used = step.get("playbook_id")
        if used:
            deltas.append({"op": "feedback", "id": used,
                           "helpful": bool(step.get("ok"))})
    return {"generator": "trajectory", "reflector_deltas": deltas,
            "curator": "deterministic_merge"}


# ---------- 2. GEPA Pareto ----------

def pareto_frontier(candidates: list[dict]) -> list[dict]:
    """多目标前沿: success 越高越好, cost/steps 越低越好。

    被支配者(另一候选三维都不差且至少一维更好)剔除。
    """
    def dims(c):
        return (float(c.get("success", 0)), -float(c.get("cost", 0)),
                -float(c.get("steps", 0)))
    front = []
    for c in candidates or []:
        dc = dims(c)
        dominated = False
        for o in candidates:
            if o is c:
                continue
            do = dims(o)
            if all(a >= b for a, b in zip(do, dc)) and \
                    any(a > b for a, b in zip(do, dc)):
                dominated = True
                break
        if not dominated:
            front.append(c)
    return front


def gepa_credit(trace: list[dict]) -> list[dict]:
    """反思诊断信用分配: 失败步 blame, 成功步 credit, 按步归一。"""
    out = []
    for i, step in enumerate(trace or []):
        ok = bool(step.get("ok"))
        out.append({"index": i, "component": step.get("component", ""),
                    "credit": 1.0 if ok else -1.0,
                    "diagnosis": step.get("diagnosis", "")})
    total = sum(abs(x["credit"]) for x in out) or 1
    for x in out:
        x["share"] = round(x["credit"] / total, 6)
    return out


def gepa_crossover(a: dict, b: dict, bounds: dict) -> dict:
    """遗传组合: 数值参数取均值后限幅, 文本取 a, 来源记录双亲。"""
    child = {}
    for k in set(a) | set(b):
        va, vb = a.get(k), b.get(k)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            v = (float(va) + float(vb)) / 2
            lo, hi = bounds.get(k, (None, None))
            if lo is not None:
                v = max(float(lo), v)
            if hi is not None:
                v = min(float(hi), v)
            child[k] = round(v, 6)
        else:
            child[k] = va if va is not None else vb
    child["_parents"] = [a.get("_id"), b.get("_id")]
    return child


# ---------- 3. A-MEM Zettelkasten ----------

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{2,}|[\u4e00-\u9fff]{2,}")


def _tokens(text: str) -> list[str]:
    """英文词 + 中文二元组, 无分词库的确定性近似。"""
    out = []
    for w in _WORD.findall(str(text or "")):
        if re.fullmatch(r"[\u4e00-\u9fff]+", w) and len(w) > 2:
            out.extend(w[i:i + 2] for i in range(len(w) - 1))
        else:
            out.append(w.lower())
    return out


def atomic_note(text: str, context: str = "") -> dict:
    """原子笔记: 关键词/标签/上下文确定性抽取, 不调模型。"""
    words = _tokens(str(text or ""))
    freq = Counter(words)
    keywords = [w for w, _ in freq.most_common(8)]
    tags = sorted({w for w in keywords if len(w) >= 3})[:6]
    return {"id": hashlib.sha1(str(text).encode()).hexdigest()[:12],
            "content": str(text or "").strip(), "keywords": keywords,
            "tags": tags, "context": str(context or "")[:500],
            "links": []}


def link_notes(notes: list[dict], min_shared: int = 2) -> list[dict]:
    """自动链接: 共享关键词达阈值双向链接, 不改内容。"""
    out = [dict(n, links=list(n.get("links") or [])) for n in notes or []]
    for i, a in enumerate(out):
        ka = set(a.get("keywords") or [])
        for b in out[i + 1:]:
            if len(ka & set(b.get("keywords") or [])) >= min_shared:
                if b["id"] not in a["links"]:
                    a["links"].append(b["id"])
                if a["id"] not in b["links"]:
                    b["links"].append(a["id"])
    return out


def neighbor_evolution(new_note: dict, notes: list[dict]) -> list[dict]:
    """新记忆触发邻居演化建议: 只产候选 dict, 经合同, 不直接改写。"""
    kn = set(new_note.get("keywords") or [])
    cands = []
    for n in notes or []:
        shared = kn & set(n.get("keywords") or [])
        if len(shared) >= 2:
            cands.append({
                "kind": "neighbor_evolution", "target_id": n["id"],
                "shared_keywords": sorted(shared),
                "suggestion": "复核邻居笔记上下文是否需补充新证据",
                "requires_contract": True, "auto_applied": False})
    return cands


# ---------- 4. Hindsight 四网络 ----------

_NETWORKS = ("world", "experience", "entity", "belief")


class Hindsight:
    """四网络分开存: 世界事实/经历/实体摘要/信念(带置信度)。"""

    def __init__(self):
        self.nets: dict[str, list[dict]] = {k: [] for k in _NETWORKS}

    def retain(self, network: str, content: str,
               confidence: float = 0.5) -> dict:
        if network not in _NETWORKS:
            raise ValueError(f"unknown network {network}")
        item = {"id": hashlib.sha1(
            (network + str(content)).encode()).hexdigest()[:12],
            "content": str(content).strip(),
            "confidence": max(0.0, min(1.0, float(confidence))),
            "evidence_for": 0, "evidence_against": 0}
        self.nets[network].append(item)
        return item

    def recall(self, query: str, networks: tuple = _NETWORKS,
               top_k: int = 5) -> list[dict]:
        q = set(_tokens(str(query or "")))
        scored = []
        for net in networks:
            for item in self.nets.get(net, []):
                words = set(_tokens(item["content"]))
                score = len(q & words)
                if score:
                    scored.append((score, net, item))
        scored.sort(key=lambda x: -x[0])
        return [{"network": net, **item}
                for _, net, item in scored[:max(1, int(top_k))]]

    def reflect_belief(self, belief_id: str, supports: bool,
                       strength: float = 1.0) -> dict | None:
        """信念被证据更新: 贝叶斯式对数几率更新, 有界。"""
        for item in self.nets["belief"]:
            if item["id"] == belief_id:
                s = max(0.0, min(3.0, float(strength)))
                key = "evidence_for" if supports else "evidence_against"
                item[key] += 1
                p = max(0.01, min(0.99, item["confidence"]))
                logit = math.log(p / (1 - p)) + (s if supports else -s)
                item["confidence"] = round(1 / (1 + math.exp(-logit)), 6)
                return item
        return None


# ---------- 5. AWM 工作流归纳 ----------

_SLOT = re.compile(r"\d+(?:\.\d+)?|\"[^\"]*\"|'[^']*'|[\w.-]+@[\w.-]+")


def induce_workflow(trajectory: dict) -> dict:
    """成功轨迹归纳参数化例程: 数值/引号/邮箱抽象为变量槽。"""
    steps = []
    slots = []
    for step in trajectory.get("steps") or []:
        action = str(step.get("action") or "")
        def repl(m):
            name = f"slot_{len(slots) + 1}"
            slots.append({"name": name, "example": m.group(0)})
            return "{" + name + "}"
        steps.append({"action": _SLOT.sub(repl, action),
                      "tool": step.get("tool", "")})
    signature = hashlib.sha1(
        "|".join(s["action"] for s in steps).encode()).hexdigest()[:12]
    return {"signature": signature, "steps": steps, "slots": slots,
            "support": 1, "requires_contract": True}


def stream_induce(workflows: list[dict], trajectory: dict) -> list[dict]:
    """在线流式归纳: 同签名合并 support+1, 新签名追加, 不改入参。"""
    out = [dict(w) for w in workflows or []]
    new = induce_workflow(trajectory)
    for w in out:
        if w.get("signature") == new["signature"]:
            w["support"] = int(w.get("support", 1)) + 1
            return out
    out.append(new)
    return out

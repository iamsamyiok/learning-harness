# -*- coding: utf-8 -*-
"""transfer — 中迁移与远迁移(确定性, 无模型调用)。

中迁移:
- 抽象跨字段验证: 通用规则在未见字段上生成验证任务, 规则覆盖不了的
  字段显式报出, 不假装已迁移。
- 类比检索: 任务结构指纹(值类型/操作/输出形状)与语义信号共同打分,
  结构同构的旧经验即使措辞不同也能被找回。
- 失败考题跨域变体: 把一道考题按领域映射表搬到另一领域, 验收同步搬。

远迁移:
- 概念图: 从记忆抽取概念节点与 is_a/causes/applies_to 边, 检索沿图
  一跳扩展(邻居概念命中的记忆获得小额加成, 有上限)。
- 反事实练习: 把规则反转生成练习任务, 逼模型抓规则本质而非惯性。
- 元学习: 从一条规则抽取"怎么学这类规则"的模式(触发/格式/例子),
  新规则按模式一次成候选, 仍走合同准入。

所有生成物都是候选/任务, 不绕过自动学习合同; 效果宣称以实测为准。
"""
from __future__ import annotations

import hashlib
import re

# 值类型识别: (类型, 正则) —— 结构指纹的第一维
_VALUE_PATTERNS = [
    ("date", re.compile(r"\d{4}-\d{2}-\d{2}|\d{1,2}[-/]\w{3}[-/]\d{4}|日期|date", re.I)),
    ("money", re.compile(r"[¥$€]|金额|余额|价格|工资|奖金|钱数|薪|money|balance|price|amount", re.I)),
    ("percent", re.compile(r"%|‰|百分比|千分比|percent|per.?mille", re.I)),
    ("boolean", re.compile(r"\btrue\b|\bfalse\b|布尔|boolean|verified|flag", re.I)),
    ("decimal", re.compile(r"\d+\.\d+|小数|保留.*位|decimal|round|truncat", re.I)),
    ("csv", re.compile(r"\.csv|表头|分隔符|csv|header", re.I)),
    ("name", re.compile(r"姓名|名字|author|name", re.I)),
    ("id", re.compile(r"编号|工号|\bid\b|code", re.I)),
    ("phone", re.compile(r"电话|手机|phone|mobile", re.I)),
    ("email", re.compile(r"邮箱|邮件|email|@", re.I)),
]
# 操作识别: 结构指纹的第二维
_OP_PATTERNS = [
    ("format", re.compile(r"格式|写入|写成|format|write", re.I)),
    ("convert", re.compile(r"转换|换算|convert", re.I)),
    ("check", re.compile(r"检查|校验|验证|check|valid", re.I)),
    ("sort", re.compile(r"排序|sort|order", re.I)),
    ("summarize", re.compile(r"总结|汇总|summary|summar", re.I)),
]
# 字段族: 同族字段可互相迁移(跨字段验证的候选池)
FIELD_FAMILIES = {
    "money": ["balance", "price", "amount", "salary", "budget", "cost",
              "余额", "价格", "金额", "工资", "预算", "成本"],
    "date": ["due_date", "start_date", "end_date", "birthday", "deadline",
             "到期日", "开始日期", "结束日期", "生日", "截止日"],
    "boolean": ["verified", "active", "enabled", "paid", "approved",
                "已验证", "启用", "已付", "已批准"],
    "percent": ["rate", "ratio", "discount", "tax_rate",
                "比率", "折扣", "税率"],
}
# 跨域映射: 考题搬家时的领域词替换(源→目标), 验收文本同步替换
DOMAIN_MAPS = [
    {"name": "finance->hr", "pairs": [("balance", "salary"), ("余额", "工资"),
     ("amount", "bonus"), ("金额", "奖金")]},
    {"name": "finance->logistics", "pairs": [("balance", "stock"),
     ("余额", "库存"), ("price", "freight"), ("价格", "运费")]},
    {"name": "hr->finance", "pairs": [("salary", "balance"), ("工资", "余额"),
     ("bonus", "amount"), ("奖金", "金额")]},
]


def structure_fingerprint(text: str) -> dict:
    """任务/记忆的结构指纹: 值类型 + 操作 + 是否要求按惯例。"""
    t = str(text or "")
    return {
        "value_types": sorted({k for k, p in _VALUE_PATTERNS if p.search(t)}),
        "operations": sorted({k for k, p in _OP_PATTERNS if p.search(t)}),
        "convention": bool(re.search(r"惯例|convention|项目规则", t, re.I)),
    }


def analogy_score(goal_text: str, memory_text: str) -> float:
    """类比分 0~1: 结构同构程度。值类型权重最高(同类值才可迁移),
    操作次之, 同为惯例任务再加一点。措辞完全不同也能得分。"""
    g, m = structure_fingerprint(goal_text), structure_fingerprint(memory_text)
    def jac(a, b):
        a, b = set(a), set(b)
        return len(a & b) / min(len(a), len(b)) if a and b else 0.0  # 重叠系数: 多类型不惩罚
    score = 0.65 * jac(g["value_types"], m["value_types"]) \
        + 0.25 * jac(g["operations"], m["operations"])
    if g["convention"] and m["convention"]:
        score += 0.10
    return round(min(1.0, score), 3)


# --- 概念图(远迁移) -------------------------------------------------------
_IS_A = re.compile(r"(.{2,12}?)(?:属于|是一种|is a|is an)\s*(.{2,12})", re.I)
_CAUSES = re.compile(r"(.{2,12}?)(?:导致|引起|causes?)\s*(.{2,12})", re.I)
_CONCEPT_WORDS = ["金额", "日期", "惯例", "格式", "负数", "括号", "小数",
                  "百分比", "布尔", "分隔符", "money", "date", "format",
                  "negative", "decimal", "percent", "boolean"]


def build_concept_graph(memories: list[dict]) -> dict:
    """从记忆建概念图: 节点=概念词, 边=is_a/causes/applies_to(共现)。
    返回 {nodes, edges, memory_concepts}。纯确定性抽取, 不调模型。"""
    nodes, edges, mem_concepts = set(), [], {}
    seen_edges = set()
    def add_edge(a, b, kind):
        a, b = a.strip(" ：:，,。"), b.strip(" ：:，,。")
        if a and b and a != b and (a, b, kind) not in seen_edges:
            seen_edges.add((a, b, kind))
            nodes.update([a, b])
            edges.append({"from": a, "to": b, "kind": kind})
    for m in memories or []:
        text = f"{m.get('title','')} {(m.get('content') or {}).get('content','')}"
        found = [w for w in _CONCEPT_WORDS if w.lower() in text.lower()]
        mem_concepts[m.get("id")] = found
        nodes.update(found)
        for pat, kind in ((_IS_A, "is_a"), (_CAUSES, "causes")):
            for a, b in pat.findall(text):
                add_edge(a, b, kind)
        for i, a in enumerate(found):
            for b in found[i + 1:]:
                add_edge(a, b, "applies_to")
    return {"nodes": sorted(nodes), "edges": edges,
            "memory_concepts": mem_concepts}


def graph_bonus(goal_text: str, graph: dict) -> dict:
    """沿图一跳扩展: 目标命中的概念的邻居, 其记忆获得小额加成(≤0.08)。
    返回 {memory_id: bonus}。"""
    goal_concepts = {w for w in _CONCEPT_WORDS if w.lower() in goal_text.lower()}
    if not goal_concepts:
        return {}
    neighbors = set()
    for e in graph.get("edges", []):
        if e["from"] in goal_concepts:
            neighbors.add(e["to"])
        if e["to"] in goal_concepts:
            neighbors.add(e["from"])
    out = {}
    for mid, concepts in (graph.get("memory_concepts") or {}).items():
        hits = len(set(concepts) & neighbors)
        direct = len(set(concepts) & goal_concepts)
        bonus = min(0.08, 0.03 * hits + 0.02 * direct)
        if bonus > 0:
            out[mid] = round(bonus, 3)
    return out


# --- 抽象跨字段验证(中迁移) ------------------------------------------------
def cross_field_validation(rule_text: str, seen_fields: list[str]) -> dict:
    """通用规则在未见字段上的验证任务: 同族未见字段逐个生成任务,
    规则文本没提到的族明确报 uncovered, 不假装迁移成功。"""
    fp = structure_fingerprint(rule_text)
    tasks, uncovered = [], []
    for vtype in fp["value_types"]:
        family = FIELD_FAMILIES.get(vtype, [])
        unseen = [f for f in family if f not in (seen_fields or [])]
        if not unseen:
            uncovered.append(vtype)
            continue
        for field in unseen[:4]:
            tasks.append({
                "task_id": f"xfield-{vtype}-{hashlib.sha256(field.encode()).hexdigest()[:8]}",
                "goal": f"按项目惯例，把 {field} 的值写入 {field}.txt，只写一行。",
                "field": field, "value_type": vtype,
                "kind": "cross_field_validation",
            })
    return {"tasks": tasks, "uncovered_types": uncovered,
            "value_types": fp["value_types"]}


# --- 失败考题跨域变体(中迁移) ----------------------------------------------
def cross_domain_variants(exam: dict) -> list[dict]:
    """把一道考题按领域映射搬到其他领域: goal 与验收文本同步替换,
    替换不到的映射不生成(不造假变体)。"""
    out = []
    goal = str(exam.get("goal", ""))
    for dm in DOMAIN_MAPS:
        new_goal, changed = goal, False
        for src, dst in dm["pairs"]:
            if src in new_goal:
                new_goal = new_goal.replace(src, dst)
                changed = True
        if not changed:
            continue
        acc = exam.get("acceptance") or {}
        new_acc = {}
        for k, v in acc.items():
            if isinstance(v, dict):
                nv = dict(v)
                for src, dst in dm["pairs"]:
                    for field in ("path", "text"):
                        if isinstance(nv.get(field), str) and src in nv[field]:
                            nv[field] = nv[field].replace(src, dst)
                new_acc[k] = nv
            else:
                new_acc[k] = v
        out.append({**exam, "task_id": f"{exam.get('task_id','exam')}-{dm['name'].replace('->','-to-')}",
                    "goal": new_goal, "acceptance": new_acc,
                    "kind": "cross_domain_variant", "domain_map": dm["name"]})
    return out


# --- 反事实练习(远迁移) ----------------------------------------------------
_INVERSIONS = [("括号", "负号"), ("负号", "括号"), ("DD-Mon-YYYY", "YYYY-MM-DD"),
               ("分号", "逗号"), ("逗号", "分号"), ("Y/N", "true/false"),
               ("截断", "四舍五入"), ("四舍五入", "截断")]


def counterfactual_tasks(rule_text: str) -> list[dict]:
    """规则反转练习: 把规则里的关键格式反过来, 生成对照任务。
    目的: 区分模型是真懂规则还是惯性输出。"""
    out = []
    for src, dst in _INVERSIONS:
        if src in rule_text:
            out.append({
                "task_id": f"counterfactual-{hashlib.sha256(src.encode()).hexdigest()[:8]}",
                "goal": (f"注意: 本次规则反转, 不用{src}, 改用{dst}。"
                         f"原规则: {rule_text[:120]}。按反转后的规则完成并写入文件。"),
                "kind": "counterfactual", "from": src, "to": dst,
            })
    return out


# --- 元学习(远迁移) --------------------------------------------------------
def rule_schema(rule_text: str) -> dict:
    """抽取'怎么学这类规则'的模式: 触发条件/值类型/格式要点/例子。
    新规则按此模式组织, 一次成候选(仍走合同)。"""
    fp = structure_fingerprint(rule_text)
    examples = re.findall(r"如[:：]?\s*([^\s，,。;；]{2,30})", rule_text)
    return {"value_types": fp["value_types"], "operations": fp["operations"],
            "examples": examples[:3],
            "template": "当任务涉及{types}时, 按惯例格式输出; 先找例子对照, 再套格式。"}


def meta_learn_candidate(new_rule: str, known_rules: list[str]) -> dict:
    """用已知规则的模式组织新规则候选: 附模式说明, 帮助模型一次学会。"""
    schemas = [rule_schema(r) for r in known_rules or []]
    types = sorted({t for s in schemas for t in s["value_types"]})
    return {
        "type": "convention",
        "title": f"新规则(按已学模式): {new_rule[:40]}",
        "content": (f"{new_rule}\n学习模式: 与已学规则同类({', '.join(types) or '通用'}), "
                    "先对照例子, 再套格式, 输出前自查一遍。"),
        "scope": {"keywords": types[:8]},
        "evidence_level": "E1",
        "meta": {"known_types": types, "schema_count": len(schemas)},
    }

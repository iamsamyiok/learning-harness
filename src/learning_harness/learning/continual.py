"""持续学习补强: 借思想不借代码。

- MemRL: 意图-经验-效用三元组, 两阶段检索(相关性召回 -> 效用重排),
  效用按结果奖励 TD 更新, 模型权重不动。
- ARROW: 双缓冲回放(短期近期 + 长期保多样性), 抗遗忘。
- PSN: 成熟度门控(可靠技能稳定, 不确定技能可塑) + 故障定位信用分配。
- Continual 流测评: 任务间隔复现, 分开测记住(同类新例)与泛化(未见类)。
- EvolvingAgent 世界模型-lite: 行动前预测结果, 行动后验证, 预测误差驱动探索。
全部纯函数/轻状态, 经现有学习合同治理, 不执行模型生成代码。
"""
from __future__ import annotations

import math
from collections import Counter


def utility_update(q: float, reward: float, alpha: float = 0.2) -> float:
    """TD 式效用更新, 有界 [0,1]。reward 1 成功 0 失败。"""
    q = max(0.0, min(1.0, float(q)))
    r = max(0.0, min(1.0, float(reward)))
    a = max(0.0, min(1.0, float(alpha)))
    return round(q + a * (r - q), 6)


def two_phase_rank(candidates: list[dict], top_k: int = 5,
                   utility_weight: float = 0.35) -> list[dict]:
    """阶段A 相关性召回(调用方已召回) -> 阶段B 效用重排。

    candidates 每项含 relevance, utility(缺省0.5中性), 其余原样保留。
    相关性低于召回池最高一半者不靠效用翻盘, 防高效用噪声。
    """
    if not candidates:
        return []
    pool = sorted(candidates, key=lambda c: -float(c.get("relevance", 0)))
    floor = float(pool[0].get("relevance", 0)) * 0.5
    pool = [c for c in pool if float(c.get("relevance", 0)) >= floor]
    w = max(0.0, min(0.8, float(utility_weight)))
    ranked = sorted(
        pool,
        key=lambda c: -((1 - w) * float(c.get("relevance", 0))
                        + w * float(c.get("utility", 0.5))))
    return ranked[:max(1, int(top_k))]


class DualBufferReplay:
    """ARROW 双缓冲: 短期 FIFO 近期, 长期按类型保多样性采样。"""

    def __init__(self, short_cap: int = 50, long_cap: int = 200):
        self.short_cap = max(1, int(short_cap))
        self.long_cap = max(1, int(long_cap))
        self.short: list[dict] = []
        self.long: list[dict] = []

    def add(self, item: dict) -> None:
        self.short.append(item)
        if len(self.short) > self.short_cap:
            evicted = self.short.pop(0)
            self._admit_long(evicted)

    def _admit_long(self, item: dict) -> None:
        if len(self.long) < self.long_cap:
            self.long.append(item)
            return
        counts = Counter(i.get("kind", "") for i in self.long)
        kind = item.get("kind", "")
        # 新类型或稀有类型挤掉最常见类型的最旧一条, 保多样性
        most = counts.most_common(1)[0]
        if counts.get(kind, 0) < most[1]:
            for idx, old in enumerate(self.long):
                if old.get("kind", "") == most[0]:
                    self.long[idx] = item
                    return

    def sample(self, n: int = 10) -> list[dict]:
        """回放采样: 近期一半 + 长期按类型轮转一半, 去重。"""
        n = max(1, int(n))
        out: list[dict] = []
        seen: set[int] = set()
        for item in reversed(self.short):
            if len(out) >= (n + 1) // 2:
                break
            out.append(item)
            seen.add(id(item))
        by_kind: dict[str, list[dict]] = {}
        for item in self.long:
            by_kind.setdefault(item.get("kind", ""), []).append(item)
        kinds = sorted(by_kind)
        i = 0
        while len(out) < n and kinds:
            progressed = False
            for kind in kinds:
                bucket = by_kind[kind]
                if i < len(bucket) and id(bucket[i]) not in seen:
                    out.append(bucket[i])
                    seen.add(id(bucket[i]))
                    progressed = True
                    if len(out) >= n:
                        break
            i += 1
            if not progressed and i > max((len(b) for b in by_kind.values()),
                                          default=0):
                break
        return out[:n]


def maturity_gate(verified: int, regressions: int) -> dict:
    """PSN 成熟度门控: 可靠的稳定(小步), 不确定的可塑(大步)。"""
    v, r = max(0, int(verified)), max(0, int(regressions))
    total = v + r
    rate = (v + 1) / (total + 2)  # Laplace 平滑
    if total >= 8 and rate >= 0.8:
        return {"maturity": "stable", "step": 0.05, "rate": round(rate, 3),
                "reason_code": "MATURITY_STABLE_SMALL_STEP"}
    if total >= 4 and rate < 0.4:
        return {"maturity": "fragile", "step": 0.3, "rate": round(rate, 3),
                "reason_code": "MATURITY_FRAGILE_REPAIR"}
    return {"maturity": "plastic", "step": 0.2, "rate": round(rate, 3),
            "reason_code": "MATURITY_PLASTIC"}


def fault_localize(steps: list[dict]) -> dict:
    """PSN 故障定位: 轨迹步含 name/ok, 信用按距失败远近衰减分配。"""
    if not steps:
        return {"blame": {}, "first_failure": None}
    fail_idx = next((i for i, s in enumerate(steps) if not s.get("ok")), None)
    if fail_idx is None:
        credit = {s.get("name", ""): round(1.0 / len(steps), 4)
                  for s in steps}
        return {"blame": {}, "credit": credit, "first_failure": None}
    blame: dict[str, float] = {}
    for i in range(fail_idx + 1):
        weight = 0.5 ** (fail_idx - i)
        name = steps[i].get("name", "")
        blame[name] = round(blame.get(name, 0.0) + weight, 4)
    total = sum(blame.values()) or 1.0
    blame = {k: round(v / total, 4) for k, v in blame.items()}
    return {"blame": blame, "first_failure": steps[fail_idx].get("name", "")}


def stream_score(events: list[dict]) -> dict:
    """持续流测评: events 含 kind seen/unseen, ok, gap(距上次同类间隔)。

    分开报记住率(见过类新例)与泛化率(未见类), 及间隔后保持率。
    """
    def rate(items: list[dict]) -> float | None:
        return round(sum(1 for e in items if e.get("ok")) / len(items), 4) \
            if items else None

    seen = [e for e in events if e.get("kind") == "seen"]
    unseen = [e for e in events if e.get("kind") == "unseen"]
    after_gap = [e for e in seen if int(e.get("gap", 0)) >= 5]
    return {"memorization": rate(seen), "generalization": rate(unseen),
            "retention_after_gap": rate(after_gap),
            "n_seen": len(seen), "n_unseen": len(unseen)}


def predict_outcome(history: list[dict], kind: str) -> dict:
    """世界模型-lite: 按同类历史预测成功率与不确定性, 驱动探索。

    history 每项含 kind/ok。不确定性高(样本少或胜率近半)建议先小步试。
    """
    same = [h for h in history if h.get("kind") == kind]
    n = len(same)
    rate = (sum(1 for h in same if h.get("ok")) + 1) / (n + 2)
    uncertainty = round(1.0 / math.sqrt(n + 1)
                        + (1 - abs(rate - 0.5) * 2) * 0.3, 4)
    return {"kind": kind, "predicted_success": round(rate, 4),
            "samples": n, "uncertainty": uncertainty,
            "explore_first": uncertainty >= 0.45}

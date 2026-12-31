# -*- coding: utf-8 -*-
"""routing — 渠道成功率自学习重排(借 freehand-rs 路由池思想, 2026-12-30)。

补的短板: 自动换渠道已有, 但排序静态 —— 空响应/限速渠道每次仍被首选,
每轮先白等一轮失败才换。现按实测成功率重排:
- 样本 >=5 且成功率 <40% 的渠道降级到健康渠道之后(仍作兜底, 不删除);
- 连续失败 >=3 次熔断 cooldown_s 秒, 期间跳过; 全熔断时放行最早到期者
  做半开探活, 绝不因熔断把任务卡死;
- 每渠道日预算(daily_budget, 0=不限): 当日尝试达上限跳过, 次日本地
  日期翻篇自动恢复; 全超预算才报额度人话错误。
统计持久化到数据目录 route-stats.json(原子写), 跨进程/跨任务学习;
文件损坏只丢统计不拖垮任务(统计是优化, 不是事实源)。
只记渠道 id 与计数, 不记密钥/内容。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import date
from pathlib import Path

from ..core.fsutil import atomic_write_text

MIN_SAMPLES = 5          # 少于此样本不降级(冷启动不误伤)
DEMOTE_RATE = 0.40       # 成功率低于此降级
CIRCUIT_FAILURES = 3     # 连续失败达此数熔断
CIRCUIT_COOLDOWN_S = 120.0


def _blank(day: str) -> dict:
    return {"attempts": 0, "successes": 0, "failures": 0,
            "consecutive_failures": 0, "circuit_until": 0.0,
            "day": day, "today_calls": 0, "last_code": ""}


class RouteStats:
    """渠道统计与排序。path=None 时纯内存(测试/单次进程)。"""

    def __init__(self, path: str | Path | None = None, *,
                 cooldown_s: float = CIRCUIT_COOLDOWN_S,
                 clock=time.time, today=None):
        self.path = Path(path) if path else None
        self.cooldown_s = float(cooldown_s)
        self._clock = clock
        self._today = today or (lambda: date.today().isoformat())
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {str(k): v for k, v in raw.items()
                                  if isinstance(v, dict)}
            except (OSError, ValueError):
                self._data = {}   # 统计损坏只重置统计, 不挡任务

    # ── 内部 ──
    def _entry(self, pid: str) -> dict:
        day = self._today()
        e = self._data.setdefault(pid, _blank(day))
        for k, v in _blank(day).items():
            e.setdefault(k, v)
        if e.get("day") != day:            # 本地日期翻篇: 日预算恢复
            e["day"] = day
            e["today_calls"] = 0
        return e

    def _save(self) -> None:
        if not self.path:
            return
        try:
            atomic_write_text(self.path, json.dumps(
                self._data, ensure_ascii=False, indent=1))
        except OSError:
            pass                            # 写不进只丢跨进程学习, 不拖垮任务

    @staticmethod
    def _rate(e: dict) -> float | None:
        n = int(e.get("attempts") or 0)
        return (int(e.get("successes") or 0) / n) if n else None

    def _demoted(self, e: dict) -> bool:
        rate = self._rate(e)
        return (int(e.get("attempts") or 0) >= MIN_SAMPLES
                and rate is not None and rate < DEMOTE_RATE)

    # ── 记录 ──
    def record(self, pid: str, ok: bool, code: str = "") -> dict:
        with self._lock:
            e = self._entry(pid)
            e["attempts"] = int(e["attempts"]) + 1
            e["today_calls"] = int(e["today_calls"]) + 1
            if ok:
                e["successes"] = int(e["successes"]) + 1
                e["consecutive_failures"] = 0
                e["circuit_until"] = 0.0
                e["last_code"] = ""
            else:
                e["failures"] = int(e["failures"]) + 1
                e["consecutive_failures"] = int(e["consecutive_failures"]) + 1
                e["last_code"] = str(code or "")[:60]
                if e["consecutive_failures"] >= CIRCUIT_FAILURES:
                    e["circuit_until"] = self._clock() + self.cooldown_s
            self._save()
            return self._view(pid, e)

    def _view(self, pid: str, e: dict) -> dict:
        rate = self._rate(e)
        return {"id": pid, "attempts": int(e["attempts"]),
                "successes": int(e["successes"]), "failures": int(e["failures"]),
                "success_rate": round(rate, 3) if rate is not None else None,
                "consecutive_failures": int(e["consecutive_failures"]),
                "circuit_open": float(e["circuit_until"] or 0) > self._clock(),
                "today_calls": int(e["today_calls"]),
                "demoted": self._demoted(e), "last_code": e.get("last_code", "")}

    def snapshot(self, ids: list[str]) -> list[dict]:
        with self._lock:
            return [self._view(pid, self._entry(pid)) for pid in ids]

    def health_summary(self, ids: list[str]) -> dict:
        """渠道健康人话摘要(成本隐性自检): 谁被降级/熔断/限速, 一句话。

        healthy=False 当全部渠道被降级或熔断(降级链只剩兜底)。"""
        views = self.snapshot(ids)
        problems = []
        for v in views:
            if v["circuit_open"]:
                problems.append(f"{v['id']} 熔断中(连续失败 "
                                f"{v['consecutive_failures']} 次)")
            elif v["demoted"]:
                problems.append(f"{v['id']} 成功率 {v['success_rate']:.0%} "
                                "已降级到兜底")
            elif v["last_code"] == "MODEL_RATE_LIMIT":
                problems.append(f"{v['id']} 最近被限速")
        usable = [v for v in views if not v["circuit_open"] and not v["demoted"]]
        summary = ("渠道都健康" if not problems
                   else "；".join(problems)
                   + (f"；可用渠道 {len(usable)}/{len(views)}" if views else ""))
        return {"healthy": bool(usable) if views else False,
                "summary": summary, "channels": views}

    # ── 排序 ──
    def order(self, configs: list, complexity: float = 0.0) -> tuple[list[int], list[dict]]:
        """返回 (尝试顺序的下标列表, 跳过清单[{id, reason}])。

        健康渠道保持用户配置顺序(不擅自改偏好), 降级渠道排其后;
        熔断中/超日预算的跳过; 全被跳过时: 熔断的放行最早到期者探活,
        全超日预算则顺序为空(调用方报额度错误, 不烧已超预算渠道)。"""
        now = self._clock()
        with self._lock:
            healthy, demoted, skipped = [], [], []
            circuit = []
            for i, cfg in enumerate(configs):
                e = self._entry(cfg.id)
                budget = int(getattr(cfg, "daily_budget", 0) or 0)
                if budget > 0 and int(e["today_calls"]) >= budget:
                    skipped.append({"id": cfg.id, "reason": "daily_budget",
                                    "today_calls": int(e["today_calls"]),
                                    "daily_budget": budget})
                    continue
                if float(e["circuit_until"] or 0) > now:
                    circuit.append((float(e["circuit_until"]), i))
                    skipped.append({"id": cfg.id, "reason": "circuit_open",
                                    "retry_after_s": round(
                                        float(e["circuit_until"]) - now, 1)})
                    continue
                (demoted if self._demoted(e) else healthy).append(i)
            # 强力免费轮换(2026-12-31 用户定, 同日额度调度加强):
            # 三档——真复杂(>=2.0)强模型先上; 中等(1.0~2.0)中强档
            # (70~84)先上、稀缺强档靠后, 不拿日限 15~200 次的
            # Nemotron/Gemini Flash 烧中等任务; 简单(<1.0)稀缺强档
            # 排普通渠道之后。稀缺= strength>=85 且日预算有限(<=300),
            # 无预算上限的强档不算稀缺, 不必省。
            def _strength(i):
                return int(getattr(configs[i], "strength", 50) or 50)

            def _scarce(i):
                budget = int(getattr(configs[i], "daily_budget", 0) or 0)
                return _strength(i) >= 85 and 0 < budget <= 300
            # agent124 路由评分作同档次序: 实测成功率低的同档靠后;
            # 冷启动分数相等, 稳定排序不改配置顺序(2026-12-31 Quick124)
            from ..harness.agent124_bridge import channel_scores
            _scores = channel_scores(
                configs, [self._view(c.id, self._entry(c.id))
                          for c in configs])
            def _score(i):
                return -_scores.get(configs[i].id, 0.0)
            if complexity >= 2.0:
                healthy.sort(key=lambda i: (-_strength(i), _score(i)))
            elif complexity >= 1.0:
                healthy.sort(key=lambda i: (1 if _scarce(i) else 0,
                                            -min(_strength(i), 84),
                                            _score(i)))
            else:
                healthy.sort(key=lambda i: (1 if _scarce(i) else 0,
                                            _score(i)))
            order = healthy + demoted
            if not order and circuit:
                # 半开探活: 全熔断也不能卡死, 放行最早到期的一个
                circuit.sort()
                probe = circuit[0][1]
                order = [probe]
                skipped = [s for s in skipped
                           if s["id"] != configs[probe].id]
            return order, skipped

"""
free_pool_scheduler.py
========================
免费资源池调度优化算法 —— 纯 Python 标准库实现，无网络、无 API key、无第三方依赖。

核心能力
--------
1. 硬约束过滤：强度(strength)达标、额度(quota)充足且未过期/按时重置、
   令牌桶限速(RPM)、并发上限、熔断中渠道排除。
2. 多目标评分：强度、剩余额度比例、成功率(Beta 先验平滑 + EWMA)、延迟(越低越好)、
   当前负载(在途请求数)、额度稀缺度与重置临近度构成的"机会成本"，权重可配置。
3. 冷启动与探索：新渠道用 Beta(alpha, beta) 先验平滑成功率估计，叠加 UCB1 风格的
   探索奖励项；另支持 epsilon-贪心随机探索；两者权重均可调，且随机数生成器可注入种子
   以保证可复现。
4. 反馈更新：EWMA 更新成功率与延迟；成功时扣减额度(调用前"乐观预留"，失败时退还)；
   连续失败达到阈值触发熔断(OPEN)，冷却到期后进入半开(HALF_OPEN)试探，试探成功则
   关闭(CLOSED)熔断，试探失败则按指数退避重新打开。
5. 失败转移：同一请求可在多个渠道间按评分顺序依次尝试，排除已尝试过的渠道；当无可用
   渠道时返回结构化失败原因（强度不足/额度不足/限速中/并发已满/熔断中）以及可估计的
   最早重试时间。
6. 并发安全：所有状态变更都在单一可重入锁(RLock)保护下完成，适合多线程环境下的
   并发调用；时钟可通过 now_fn 注入，便于测试中推进/冻结时间；令牌桶随时间线性补充，
   额度按配置的重置周期周期性恢复满额。

数据与策略的简化说明见 README.md。
"""

import math
import random
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Set, Tuple

ClockFn = Callable[[], float]


# --------------------------------------------------------------------------- #
# 枚举类型
# --------------------------------------------------------------------------- #


class CircuitState(Enum):
    """熔断器状态机：CLOSED(正常) -> OPEN(熔断) -> HALF_OPEN(半开试探) -> CLOSED/OPEN"""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class FailureReason(Enum):
    """硬约束失败的结构化原因，用于失败转移与最终"无可用渠道"报告。"""

    INSUFFICIENT_STRENGTH = "insufficient_strength"
    INSUFFICIENT_QUOTA = "insufficient_quota"
    RATE_LIMITED = "rate_limited"
    CONCURRENCY_LIMIT = "concurrency_limit"
    CIRCUIT_OPEN = "circuit_open"
    DEADLINE_PASSED = "deadline_passed"
    NO_CHANNEL_AVAILABLE = "no_channel_available"


# --------------------------------------------------------------------------- #
# 配置：评分权重
# --------------------------------------------------------------------------- #


@dataclass
class ScoreWeights:
    """多目标评分权重配置。

    strength/quota_ratio/success_rate/latency/load/opportunity 六项构成加权和，
    建议（非强制）之和归一到 1.0 附近，便于直觉理解各因素相对重要性。
    ucb_c 与 epsilon 是探索强度参数，独立于上述加权和之外叠加/替代。
    ewma_alpha 是成功率与延迟指数滑动平均的平滑系数（0~1，越大越偏向最近观测）。
    """

    strength: float = 0.25
    quota_ratio: float = 0.15
    success_rate: float = 0.25
    latency: float = 0.15
    load: float = 0.10
    opportunity: float = 0.10
    ucb_c: float = 0.5
    epsilon: float = 0.05
    ewma_alpha: float = 0.3


# --------------------------------------------------------------------------- #
# 渠道（资源池节点）
# --------------------------------------------------------------------------- #


@dataclass
class Channel:
    """一个免费渠道/资源池节点及其运行时状态。"""

    id: str
    name: str
    strength: float  # 能力/质量分，约定取值范围 0~100
    quota_total: float  # 额度满额（例如：每个周期可用的请求数/积分）
    rpm_limit: float  # 限速：每分钟请求数，同时也是令牌桶容量
    concurrency_limit: int  # 并发上限（同时在途请求数）

    quota_remaining: Optional[float] = None  # 初始剩余额度，默认等于 quota_total
    quota_reset_interval: float = 0.0  # 额度重置周期（秒），<=0 表示不自动重置
    next_reset_at: Optional[float] = None  # 下一次重置的绝对时间，None 由调度器按当前时钟推算

    prior_success_alpha: float = 1.0  # Beta 先验 alpha（冷启动平滑）
    prior_success_beta: float = 1.0  # Beta 先验 beta
    init_latency_ewma: float = 1.0  # 延迟 EWMA 初始值（秒）

    circuit_fail_threshold: int = 3  # 连续失败多少次触发熔断
    circuit_base_cooldown: float = 30.0  # 熔断冷却基础时长（秒），指数退避的基数
    circuit_max_cooldown: float = 600.0  # 熔断冷却时长上限（秒）
    half_open_max_trials: int = 1  # 半开状态下允许的并发试探数

    # ---- 以下为运行时可变状态，由调度器维护，不应由外部直接赋值构造 ----
    tokens: float = field(init=False)
    last_refill_at: float = field(init=False, default=0.0)
    inflight: int = field(init=False, default=0)
    half_open_trial_inflight: int = field(init=False, default=0)
    success_ewma: float = field(init=False)
    latency_ewma: float = field(init=False)
    beta_alpha: float = field(init=False)
    beta_beta: float = field(init=False)
    consecutive_failures: int = field(init=False, default=0)
    circuit_state: CircuitState = field(init=False, default=CircuitState.CLOSED)
    open_until: float = field(init=False, default=0.0)
    open_count: int = field(init=False, default=0)
    total_attempts: int = field(init=False, default=0)
    total_successes: int = field(init=False, default=0)
    total_failures: int = field(init=False, default=0)

    def __post_init__(self) -> None:
        if self.quota_remaining is None:
            self.quota_remaining = self.quota_total
        self.tokens = float(self.rpm_limit)
        self.beta_alpha = float(self.prior_success_alpha)
        self.beta_beta = float(self.prior_success_beta)
        self.success_ewma = self.beta_alpha / (self.beta_alpha + self.beta_beta)
        self.latency_ewma = float(self.init_latency_ewma)


# --------------------------------------------------------------------------- #
# 请求
# --------------------------------------------------------------------------- #


@dataclass
class Request:
    """一次需要被路由到某个渠道的调用请求。"""

    id: str
    estimated_cost: float  # 预估消耗的额度单位
    priority: int = 0  # 优先级，数值越大越优先（当前版本用于调用方排序，调度器不强制使用）
    deadline: Optional[float] = None  # 截止时间（绝对时间戳），超过则直接判定失败
    min_strength: float = 0.0  # 最低强度要求


# --------------------------------------------------------------------------- #
# 结果对象
# --------------------------------------------------------------------------- #


@dataclass
class SelectionResult:
    """单次渠道选择的结果。"""

    ok: bool
    channel_id: Optional[str] = None
    score: Optional[float] = None
    breakdown: Optional[Dict[str, float]] = None
    all_candidates: Optional[List[Tuple[str, float, Dict[str, float]]]] = None
    reason: Optional[FailureReason] = None
    per_channel_reasons: Optional[Dict[str, FailureReason]] = None
    earliest_retry_at: Optional[float] = None


@dataclass
class FailoverAttempt:
    """失败转移过程中的一次尝试记录。"""

    channel_id: str
    score: float
    breakdown: Dict[str, float]
    success: bool
    latency: float


@dataclass
class FailoverResult:
    """失败转移流程的最终结果。"""

    ok: bool
    channel_id: Optional[str] = None
    attempts: List[FailoverAttempt] = field(default_factory=list)
    reason: Optional[FailureReason] = None
    per_channel_reasons: Optional[Dict[str, FailureReason]] = None
    earliest_retry_at: Optional[float] = None


# --------------------------------------------------------------------------- #
# 调度器
# --------------------------------------------------------------------------- #


class FreePoolScheduler:
    """免费资源池调度器：硬约束过滤 + 多目标评分 + 冷启动探索 + 反馈更新 + 失败转移。"""

    _REASON_PRIORITY: List[FailureReason] = [
        FailureReason.CIRCUIT_OPEN,
        FailureReason.INSUFFICIENT_STRENGTH,
        FailureReason.INSUFFICIENT_QUOTA,
        FailureReason.RATE_LIMITED,
        FailureReason.CONCURRENCY_LIMIT,
    ]

    def __init__(
        self,
        channels: List[Channel],
        weights: Optional[ScoreWeights] = None,
        now_fn: ClockFn = time.time,
        seed: Optional[int] = None,
    ) -> None:
        self.channels: Dict[str, Channel] = {c.id: c for c in channels}
        self.weights: ScoreWeights = weights or ScoreWeights()
        self.now_fn: ClockFn = now_fn
        self.rng: random.Random = random.Random(seed)
        self._lock = threading.RLock()
        self._global_attempts: int = 0

        now = self.now_fn()
        for ch in self.channels.values():
            ch.last_refill_at = now
            if ch.next_reset_at is None:
                ch.next_reset_at = (
                    now + ch.quota_reset_interval if ch.quota_reset_interval > 0 else float("inf")
                )

    # ------------------------------------------------------------------- #
    # 内部：状态推进（令牌补充 / 额度重置 / 熔断状态迁移）
    # ------------------------------------------------------------------- #

    def _refill_tokens(self, ch: Channel, now: float) -> None:
        if ch.rpm_limit <= 0:
            return
        elapsed = max(0.0, now - ch.last_refill_at)
        refill_rate = ch.rpm_limit / 60.0  # tokens / 秒
        ch.tokens = min(float(ch.rpm_limit), ch.tokens + elapsed * refill_rate)
        ch.last_refill_at = now

    def _maybe_reset_quota(self, ch: Channel, now: float) -> None:
        if ch.quota_reset_interval <= 0:
            return
        guard = 0
        while now >= ch.next_reset_at and guard < 100000:
            ch.quota_remaining = ch.quota_total
            ch.next_reset_at += ch.quota_reset_interval
            guard += 1

    def _maybe_transition_circuit(self, ch: Channel, now: float) -> None:
        if ch.circuit_state == CircuitState.OPEN and now >= ch.open_until:
            ch.circuit_state = CircuitState.HALF_OPEN
            ch.half_open_trial_inflight = 0

    # ------------------------------------------------------------------- #
    # 内部：硬约束过滤
    # ------------------------------------------------------------------- #

    def _hard_filter(
        self, ch: Channel, request: Request, now: float
    ) -> Tuple[bool, Optional[FailureReason], Optional[float]]:
        """返回 (是否通过, 失败原因, 预计最早可重试时间)。"""

        if ch.strength < request.min_strength:
            return False, FailureReason.INSUFFICIENT_STRENGTH, None

        if ch.circuit_state == CircuitState.OPEN:
            return False, FailureReason.CIRCUIT_OPEN, ch.open_until
        if (
            ch.circuit_state == CircuitState.HALF_OPEN
            and ch.half_open_trial_inflight >= ch.half_open_max_trials
        ):
            return False, FailureReason.CIRCUIT_OPEN, ch.open_until

        if ch.quota_remaining < request.estimated_cost:
            retry_at = (
                ch.next_reset_at
                if ch.quota_reset_interval > 0 and math.isfinite(ch.next_reset_at)
                else None
            )
            return False, FailureReason.INSUFFICIENT_QUOTA, retry_at

        if ch.tokens < 1.0:
            refill_rate = ch.rpm_limit / 60.0 if ch.rpm_limit > 0 else 0.0
            retry_at = now + (1.0 - ch.tokens) / refill_rate if refill_rate > 0 else None
            return False, FailureReason.RATE_LIMITED, retry_at

        if ch.inflight >= ch.concurrency_limit:
            return False, FailureReason.CONCURRENCY_LIMIT, None

        return True, None, None

    def _aggregate_reason(self, reasons: Dict[str, FailureReason]) -> FailureReason:
        present = set(reasons.values())
        for r in self._REASON_PRIORITY:
            if r in present:
                return r
        return FailureReason.NO_CHANNEL_AVAILABLE

    # ------------------------------------------------------------------- #
    # 内部：多目标评分
    # ------------------------------------------------------------------- #

    def _score(
        self, ch: Channel, now: float, lat_min: float, lat_max: float
    ) -> Tuple[float, Dict[str, float]]:
        """计算单个（已通过硬约束的）渠道的综合得分与各分量明细。

        归一化方法：
          - strength_norm：按固定量纲 /100 线性归一到 [0,1]（约定强度量纲为 0~100）。
          - quota_ratio：剩余额度 / 总额度，天然落在 [0,1]。
          - success_component：Beta 后验均值与观测 EWMA 各半混合，天然落在 [0,1]，
            对新渠道（样本少）主要依赖 Beta 先验，样本增多后逐渐让位给 EWMA。
          - latency_norm：在"当前这批候选渠道"范围内做 min-max 归一（延迟越低分越高）；
            该归一化是相对候选集合的，不是全局绝对值。
          - load_score：1 - 在途请求数/并发上限，落在 [0,1]。
          - opportunity_score：额度比例与"重置临近度"的组合，用来表达"机会成本"：
            额度充裕，或虽稀缺但即将重置（用了也很快能补回来）时得分高；
            额度稀缺且距离重置还很久时得分低（鼓励为后续更重要的请求保留额度）。
          - ucb_bonus：UCB1 风格探索奖励 c * sqrt(ln(全局尝试数+2) / (该渠道尝试数+1))，
            尝试次数越少奖励越大，用于冷启动阶段把新渠道的分数适当抬高。
        """

        w = self.weights

        strength_norm = max(0.0, min(1.0, ch.strength / 100.0))

        quota_ratio = (ch.quota_remaining / ch.quota_total) if ch.quota_total > 0 else 0.0
        quota_ratio = max(0.0, min(1.0, quota_ratio))

        beta_mean = ch.beta_alpha / (ch.beta_alpha + ch.beta_beta)
        success_component = 0.5 * beta_mean + 0.5 * ch.success_ewma
        success_component = max(0.0, min(1.0, success_component))

        if lat_max > lat_min:
            latency_norm = (lat_max - ch.latency_ewma) / (lat_max - lat_min)
        else:
            latency_norm = 1.0
        latency_norm = max(0.0, min(1.0, latency_norm))

        load_score = (
            1.0 - (ch.inflight / ch.concurrency_limit) if ch.concurrency_limit > 0 else 0.0
        )
        load_score = max(0.0, min(1.0, load_score))

        if ch.quota_reset_interval > 0 and math.isfinite(ch.next_reset_at):
            time_to_reset = max(0.0, ch.next_reset_at - now)
            imminence = 1.0 - min(1.0, time_to_reset / ch.quota_reset_interval)
        else:
            imminence = 0.0
        opportunity_score = quota_ratio + (1.0 - quota_ratio) * imminence
        opportunity_score = max(0.0, min(1.0, opportunity_score))

        base_score = (
            w.strength * strength_norm
            + w.quota_ratio * quota_ratio
            + w.success_rate * success_component
            + w.latency * latency_norm
            + w.load * load_score
            + w.opportunity * opportunity_score
        )

        n_i = ch.total_attempts
        n_total = self._global_attempts
        ucb_bonus = w.ucb_c * math.sqrt(math.log(n_total + 2) / (n_i + 1))

        score = base_score + ucb_bonus
        breakdown = {
            "strength_norm": strength_norm,
            "quota_ratio": quota_ratio,
            "success_component": success_component,
            "latency_norm": latency_norm,
            "load_score": load_score,
            "opportunity_score": opportunity_score,
            "base_score": base_score,
            "ucb_bonus": ucb_bonus,
            "total_score": score,
        }
        return score, breakdown

    # ------------------------------------------------------------------- #
    # 公开 API：选择渠道（并发安全，选中即预留资源）
    # ------------------------------------------------------------------- #

    def select_channel(
        self,
        request: Request,
        exclude: Optional[Set[str]] = None,
        now: Optional[float] = None,
    ) -> SelectionResult:
        """为一次请求选择最优渠道。

        选中后会立即原子地预留资源（扣减令牌、扣减额度、增加在途计数），
        以保证并发场景下不会超发。调用方之后必须调用 `complete()` 释放资源
        并反馈结果。
        """

        exclude = exclude or set()
        now = now if now is not None else self.now_fn()

        with self._lock:
            if request.deadline is not None and now > request.deadline:
                return SelectionResult(
                    ok=False, reason=FailureReason.DEADLINE_PASSED, per_channel_reasons={}
                )

            eligible: List[Channel] = []
            reasons: Dict[str, FailureReason] = {}
            retry_candidates: List[float] = []

            for ch in self.channels.values():
                if ch.id in exclude:
                    continue
                self._refill_tokens(ch, now)
                self._maybe_reset_quota(ch, now)
                self._maybe_transition_circuit(ch, now)

                ok, reason, retry_at = self._hard_filter(ch, request, now)
                if not ok:
                    assert reason is not None
                    reasons[ch.id] = reason
                    if retry_at is not None and math.isfinite(retry_at):
                        retry_candidates.append(retry_at)
                    continue
                eligible.append(ch)

            if not eligible:
                earliest = min(retry_candidates) if retry_candidates else None
                agg_reason = self._aggregate_reason(reasons)
                return SelectionResult(
                    ok=False,
                    reason=agg_reason,
                    per_channel_reasons=reasons,
                    earliest_retry_at=earliest,
                )

            latencies = [c.latency_ewma for c in eligible]
            lat_min, lat_max = min(latencies), max(latencies)

            scored: List[Tuple[Channel, float, Dict[str, float]]] = []
            for ch in eligible:
                score, breakdown = self._score(ch, now, lat_min, lat_max)
                scored.append((ch, score, breakdown))

            if self.rng.random() < self.weights.epsilon:
                chosen = self.rng.choice(scored)
            else:
                chosen = max(scored, key=lambda t: t[1])

            ch, score, breakdown = chosen

            # 原子预留资源
            ch.tokens -= 1.0
            ch.quota_remaining -= request.estimated_cost
            ch.inflight += 1
            if ch.circuit_state == CircuitState.HALF_OPEN:
                ch.half_open_trial_inflight += 1

            return SelectionResult(
                ok=True,
                channel_id=ch.id,
                score=score,
                breakdown=breakdown,
                all_candidates=[(c.id, s, b) for c, s, b in scored],
            )

    # ------------------------------------------------------------------- #
    # 公开 API：反馈结果（更新统计、释放资源、熔断状态机）
    # ------------------------------------------------------------------- #

    def complete(
        self,
        channel_id: str,
        request: Request,
        success: bool,
        observed_latency: float,
        now: Optional[float] = None,
    ) -> None:
        """汇报一次调用的结果。

        策略：
          - 成功：额度在选择时已扣减，不退还（表示真实消耗）。
          - 失败：额度全额退还（选择时是"乐观预留"，失败视为未消耗资源），
            退还后 clamp 到 quota_total 以内防止浮点误差溢出。
          - 成功率与延迟均用 EWMA 滑动平均更新；同时更新 Beta(alpha, beta) 计数
            （成功 alpha+=1，失败 beta+=1），供下次评分的 success_component 使用。
          - 熔断器：
              CLOSED 态下连续失败达到 circuit_fail_threshold -> 打开(OPEN)，
              冷却时间按 circuit_base_cooldown * 2^(open_count-1) 指数退避，
              上限 circuit_max_cooldown。
              HALF_OPEN 态下：试探成功 -> 关闭(CLOSED)并清零退避计数；
                              试探失败 -> 重新打开(OPEN)，退避计数继续增加。
              任意状态下只要成功一次，连续失败计数清零。
        """

        now = now if now is not None else self.now_fn()

        with self._lock:
            ch = self.channels[channel_id]
            ch.inflight = max(0, ch.inflight - 1)
            was_half_open = ch.circuit_state == CircuitState.HALF_OPEN
            if was_half_open:
                ch.half_open_trial_inflight = max(0, ch.half_open_trial_inflight - 1)

            if not success:
                ch.quota_remaining = min(ch.quota_total, ch.quota_remaining + request.estimated_cost)

            a = self.weights.ewma_alpha
            obs = 1.0 if success else 0.0
            ch.success_ewma = (1 - a) * ch.success_ewma + a * obs
            ch.latency_ewma = (1 - a) * ch.latency_ewma + a * observed_latency

            if success:
                ch.beta_alpha += 1.0
                ch.total_successes += 1
            else:
                ch.beta_beta += 1.0
                ch.total_failures += 1
            ch.total_attempts += 1
            self._global_attempts += 1

            if success:
                ch.consecutive_failures = 0
                if ch.circuit_state in (CircuitState.OPEN, CircuitState.HALF_OPEN):
                    ch.circuit_state = CircuitState.CLOSED
                    ch.open_count = 0
            else:
                ch.consecutive_failures += 1
                if was_half_open:
                    self._trip_circuit(ch, now)
                elif ch.consecutive_failures >= ch.circuit_fail_threshold:
                    self._trip_circuit(ch, now)

    def _trip_circuit(self, ch: Channel, now: float) -> None:
        ch.open_count += 1
        cooldown = min(
            ch.circuit_max_cooldown, ch.circuit_base_cooldown * (2 ** (ch.open_count - 1))
        )
        ch.circuit_state = CircuitState.OPEN
        ch.open_until = now + cooldown
        ch.consecutive_failures = 0

    # ------------------------------------------------------------------- #
    # 公开 API：失败转移（同一请求依次尝试不同渠道）
    # ------------------------------------------------------------------- #

    def run_with_failover(
        self,
        request: Request,
        executor: Callable[[Channel, Request, float], Tuple[bool, float]],
        max_attempts: Optional[int] = None,
        now: Optional[float] = None,
    ) -> FailoverResult:
        """对同一请求按评分顺序依次尝试渠道，直到成功或无可用渠道/达到尝试上限。

        `executor(channel, request, now) -> (success, latency)` 由调用方提供，
        用于实际发起调用（或在演示/测试中模拟调用结果）。
        """

        tried: Set[str] = set()
        attempts: List[FailoverAttempt] = []
        limit = max_attempts if max_attempts is not None else len(self.channels)

        for _ in range(max(1, limit)):
            t = now if now is not None else self.now_fn()
            sel = self.select_channel(request, exclude=tried, now=t)
            if not sel.ok:
                return FailoverResult(
                    ok=False,
                    attempts=attempts,
                    reason=sel.reason,
                    per_channel_reasons=sel.per_channel_reasons,
                    earliest_retry_at=sel.earliest_retry_at,
                )

            tried.add(sel.channel_id)
            ch = self.channels[sel.channel_id]
            success, latency = executor(ch, request, t)
            self.complete(sel.channel_id, request, success, latency, now=t)
            attempts.append(
                FailoverAttempt(
                    channel_id=sel.channel_id,
                    score=sel.score if sel.score is not None else 0.0,
                    breakdown=sel.breakdown or {},
                    success=success,
                    latency=latency,
                )
            )
            if success:
                return FailoverResult(ok=True, channel_id=sel.channel_id, attempts=attempts)

        return FailoverResult(
            ok=False,
            attempts=attempts,
            reason=FailureReason.NO_CHANNEL_AVAILABLE,
            per_channel_reasons={},
            earliest_retry_at=None,
        )

    # ------------------------------------------------------------------- #
    # 辅助：状态查看
    # ------------------------------------------------------------------- #

    def describe(self, now: Optional[float] = None) -> str:
        now = now if now is not None else self.now_fn()
        lines = []
        for ch in self.channels.values():
            lines.append(
                f"[{ch.id:16s}] state={ch.circuit_state.value:10s} "
                f"quota={ch.quota_remaining:7.1f}/{ch.quota_total:<7.1f} "
                f"tokens={ch.tokens:6.1f}/{ch.rpm_limit:<6.0f} "
                f"inflight={ch.inflight}/{ch.concurrency_limit} "
                f"success_ewma={ch.success_ewma:.2f} latency_ewma={ch.latency_ewma:.2f}s "
                f"attempts={ch.total_attempts:3d} (ok={ch.total_successes}, fail={ch.total_failures})"
            )
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# 演示 main
# --------------------------------------------------------------------------- #


def _build_demo_channels() -> List[Channel]:
    return [
        Channel(
            id="A_strong_slow",
            name="强力但慢",
            strength=95.0,
            quota_total=100.0,
            rpm_limit=30.0,
            concurrency_limit=4,
            quota_reset_interval=120.0,
            prior_success_alpha=9.0,
            prior_success_beta=1.0,
            init_latency_ewma=2.5,
        ),
        Channel(
            id="B_fast_cheap",
            name="快速且额度充裕",
            strength=60.0,
            quota_total=500.0,
            rpm_limit=120.0,
            concurrency_limit=10,
            quota_reset_interval=120.0,
            prior_success_alpha=19.0,
            prior_success_beta=1.0,
            init_latency_ewma=0.3,
        ),
        Channel(
            id="C_flaky",
            name="不稳定渠道",
            strength=70.0,
            quota_total=200.0,
            rpm_limit=60.0,
            concurrency_limit=5,
            quota_reset_interval=120.0,
            prior_success_alpha=3.0,
            prior_success_beta=3.0,
            init_latency_ewma=1.0,
            circuit_fail_threshold=2,
            circuit_base_cooldown=10.0,
        ),
        Channel(
            id="D_cold_start",
            name="冷启动新渠道",
            strength=80.0,
            quota_total=300.0,
            rpm_limit=60.0,
            concurrency_limit=5,
            quota_reset_interval=120.0,
            prior_success_alpha=1.0,
            prior_success_beta=1.0,
            init_latency_ewma=1.0,
        ),
    ]


def _demo_executor_factory(sim_rng: random.Random) -> Callable[[Channel, Request, float], Tuple[bool, float]]:
    """构造演示用的模拟执行函数：按渠道预设的"真实"成功率与延迟分布模拟结果。"""

    true_success_prob = {
        "A_strong_slow": 0.92,
        "B_fast_cheap": 0.95,
        "C_flaky": 0.15,  # 刻意设低以触发熔断
        "D_cold_start": 0.85,
    }
    true_latency_mean = {
        "A_strong_slow": 2.3,
        "B_fast_cheap": 0.35,
        "C_flaky": 1.1,
        "D_cold_start": 0.9,
    }

    def executor(ch: Channel, request: Request, now: float) -> Tuple[bool, float]:
        p = true_success_prob.get(ch.id, 0.8)
        success = sim_rng.random() < p
        base_lat = true_latency_mean.get(ch.id, 1.0)
        latency = max(0.01, sim_rng.gauss(base_lat, base_lat * 0.15))
        return success, latency

    return executor


def main() -> None:
    print("=" * 78)
    print("免费资源池调度优化算法 —— 演示")
    print("=" * 78)

    clock = {"t": 1_000_000.0}

    def now_fn() -> float:
        return clock["t"]

    channels = _build_demo_channels()
    weights = ScoreWeights(ucb_c=0.6, epsilon=0.05)
    scheduler = FreePoolScheduler(channels, weights=weights, now_fn=now_fn, seed=42)
    sim_rng = random.Random(7)
    executor = _demo_executor_factory(sim_rng)

    requests = []
    for i in range(16):
        requests.append(
            Request(
                id=f"req-{i:02d}",
                estimated_cost=float(1 + (i % 3)),
                priority=1 + (i % 3),
                deadline=clock["t"] + 3600.0,
                min_strength=[0.0, 50.0, 75.0][i % 3],
            )
        )

    print("\n初始渠道状态：")
    print(scheduler.describe(now=clock["t"]))

    print("\n--- 开始逐个请求调度（含突发请求以展示限速，以及时间推进以展示额度重置/熔断恢复）---\n")

    for i, req in enumerate(requests):
        # 前 6 个请求模拟突发（几乎不推进时间），之后每个请求推进若干秒
        if i < 6:
            clock["t"] += 0.1
        elif i == 10:
            # 故意跳跃较长时间，触发熔断冷却结束 + 可能的额度重置
            clock["t"] += 25.0
        else:
            clock["t"] += 3.0

        result = scheduler.run_with_failover(req, executor, now=clock["t"])

        if result.ok:
            last = result.attempts[-1]
            tried_str = " -> ".join(a.channel_id for a in result.attempts)
            print(
                f"[{req.id}] 最低强度={req.min_strength:5.1f} 成本={req.estimated_cost:.0f} "
                f"=> 成功于 {last.channel_id} (尝试路径: {tried_str}) "
                f"score={last.score:.3f} latency={last.latency:.2f}s"
            )
            print(f"         得分明细: {last.breakdown}")
        else:
            reason = result.reason.value if result.reason else "unknown"
            retry = f"{result.earliest_retry_at:.1f}" if result.earliest_retry_at else "N/A"
            tried_str = " -> ".join(a.channel_id for a in result.attempts) or "(无)"
            print(
                f"[{req.id}] 最低强度={req.min_strength:5.1f} 成本={req.estimated_cost:.0f} "
                f"=> 失败！原因={reason} 最早可重试时间={retry} 已尝试: {tried_str}"
            )

    print("\n--- 最终渠道统计 ---")
    print(scheduler.describe(now=clock["t"]))


if __name__ == "__main__":
    main()

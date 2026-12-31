"""Capability/health/cost/latency/load-aware router with circuit breaking.

The router never performs network calls: it only scores Target records that
are registered with it in-process. Every decision is fully explainable: a
RoutingDecision carries every candidate considered, its score breakdown, and
(for eliminated candidates) the precise elimination reason.
"""

from dataclasses import dataclass, field

from .models import HealthStatus, RoutingDecision, ScoredCandidate, Target


@dataclass(frozen=True)
class ScoringWeights:
    """Weights for the four scored dimensions. Should sum to 1.0 (not enforced)."""

    health: float = 0.35
    cost: float = 0.25
    latency: float = 0.20
    load: float = 0.20


_HEALTH_SCORE = {
    HealthStatus.HEALTHY: 1.0,
    HealthStatus.DEGRADED: 0.5,
    HealthStatus.DOWN: 0.0,
}


@dataclass
class _BreakerState:
    consecutive_failures: int = 0
    opened_until: float | None = None


class Router:
    """Routes tasks to the best healthy, capable, affordable, fast, idle target."""

    def __init__(
        self,
        clock,
        weights: ScoringWeights = ScoringWeights(),
        failure_threshold: int = 3,
        cooldown_s: float = 30.0,
    ) -> None:
        self._clock = clock
        self._weights = weights
        self._failure_threshold = failure_threshold
        self._cooldown_s = cooldown_s
        self._targets: dict[str, Target] = {}
        self._breakers: dict[str, _BreakerState] = {}

    def register_target(self, target: Target) -> None:
        self._targets[target.target_id] = target
        self._breakers.setdefault(target.target_id, _BreakerState())

    def update_target(self, target_id: str, **fields) -> None:
        target = self._targets[target_id]
        for name, value in fields.items():
            setattr(target, name, value)

    def get_target(self, target_id: str) -> Target:
        return self._targets[target_id]

    def _breaker_open(self, target_id: str) -> bool:
        state = self._breakers.get(target_id)
        if state is None or state.opened_until is None:
            return False
        if self._clock.now() >= state.opened_until:
            # cooldown elapsed: half-open -> allow a retry, resetting failure count
            state.opened_until = None
            state.consecutive_failures = 0
            return False
        return True

    def report_result(self, target_id: str, success: bool) -> None:
        """Feed back an execution outcome so the circuit breaker can react."""
        state = self._breakers.setdefault(target_id, _BreakerState())
        if success:
            state.consecutive_failures = 0
            state.opened_until = None
            return
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._failure_threshold:
            state.opened_until = self._clock.now() + self._cooldown_s

    def route(self, task, exclude: frozenset[str] = frozenset()) -> RoutingDecision:
        """Produce an explainable routing decision for `task`.

        task only needs `.capabilities` (frozenset[str]) and `.task_id` (str).
        """
        candidates: list[ScoredCandidate] = []
        survivors: list[Target] = []

        for target in self._targets.values():
            if target.target_id in exclude:
                candidates.append(
                    ScoredCandidate(target.target_id, None, {}, True, "excluded (prior failed attempt)")
                )
                continue
            missing = task.capabilities - target.capabilities
            if missing:
                candidates.append(
                    ScoredCandidate(
                        target.target_id, None, {}, True,
                        f"missing capabilities: {sorted(missing)}",
                    )
                )
                continue
            if target.health == HealthStatus.DOWN:
                candidates.append(ScoredCandidate(target.target_id, None, {}, True, "health=DOWN"))
                continue
            if self._breaker_open(target.target_id):
                opened_until = self._breakers[target.target_id].opened_until
                candidates.append(
                    ScoredCandidate(
                        target.target_id, None, {}, True,
                        f"circuit breaker open until t={opened_until:.2f}",
                    )
                )
                continue
            survivors.append(target)

        if survivors:
            max_cost = max(t.cost_per_1k_tokens for t in survivors) or 1.0
            max_latency = max(t.base_latency_ms for t in survivors) or 1.0
            max_load = max(t.load for t in survivors) or 1.0

            scored: list[tuple[Target, ScoredCandidate]] = []
            for target in survivors:
                norm_cost = target.cost_per_1k_tokens / max_cost if max_cost else 0.0
                norm_latency = target.base_latency_ms / max_latency if max_latency else 0.0
                norm_load = target.load / max_load if max_load else 0.0
                health_score = _HEALTH_SCORE[target.health]
                components = {
                    "health": health_score,
                    "cost": 1.0 - norm_cost,
                    "latency": 1.0 - norm_latency,
                    "load": 1.0 - norm_load,
                }
                score = (
                    self._weights.health * components["health"]
                    + self._weights.cost * components["cost"]
                    + self._weights.latency * components["latency"]
                    + self._weights.load * components["load"]
                )
                scored.append((target, ScoredCandidate(target.target_id, score, components)))

            scored.sort(key=lambda pair: pair[1].score, reverse=True)
            candidates.extend(sc for _, sc in scored)
            chosen = scored[0][0].target_id
            reason = f"selected '{chosen}' by highest weighted score among {len(survivors)} eligible target(s)"
        else:
            chosen = None
            reason = "no eligible target: all candidates were eliminated"

        return RoutingDecision(
            task_id=task.task_id,
            chosen_target=chosen,
            candidates=candidates,
            timestamp=self._clock.now(),
            reason=reason,
        )

"""Shared data models for quick_agent124: tasks, targets, routing and execution results.

No third-party dependencies. No network calls. All types are plain dataclasses /
enums so they are trivially (de)serializable by the memory contract layer.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Sensitivity(Enum):
    """Sensitivity classification for a memory entry."""

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    SECRET = "secret"


class HealthStatus(Enum):
    """Health status of a routing target."""

    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"


class TaskStatus(Enum):
    """Finite set of states a Task may occupy. See scheduler.ALLOWED_TRANSITIONS."""

    PENDING = "pending"
    QUEUED = "queued"
    RUNNING = "running"
    RETRYING = "retrying"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff retry policy.

    delay_for(attempt) = min(max_delay_s, base_delay_s * multiplier ** attempt)
    attempt is 0-indexed (0 = delay before the *first* retry, i.e. after the
    initial attempt failed once).
    """

    max_retries: int = 3
    base_delay_s: float = 1.0
    multiplier: float = 2.0
    max_delay_s: float = 30.0

    def delay_for(self, attempt: int) -> float:
        if attempt < 0:
            raise ValueError("attempt must be >= 0")
        raw = self.base_delay_s * (self.multiplier ** attempt)
        return min(self.max_delay_s, raw)


@dataclass
class Task:
    """A unit of work to be routed and scheduled.

    capabilities: the set of capability tags required of a routing target.
    priority: higher value = more urgent (scheduled first).
    deadline_s: absolute virtual-clock time by which the task must complete;
        None means no deadline.
    token_budget: maximum tokens this task (including its compressed context)
        may consume.
    idempotency_key: when two submissions share a key, the second is deduped
        against the first instead of re-executing.
    """

    task_id: str
    capabilities: frozenset[str]
    priority: int = 0
    deadline_s: float | None = None
    token_budget: int = 1000
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    idempotency_key: str | None = None
    timeout_s: float = 10.0
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0


@dataclass
class Target:
    """A routable execution target (a model or tool endpoint)."""

    target_id: str
    capabilities: frozenset[str]
    cost_per_1k_tokens: float = 0.0
    base_latency_ms: float = 100.0
    health: HealthStatus = HealthStatus.HEALTHY
    load: float = 0.0  # 0.0 (idle) .. 1.0 (saturated)
    max_concurrency: int = 4


@dataclass
class ScoredCandidate:
    """One routing candidate with its score breakdown or elimination reason."""

    target_id: str
    score: float | None
    components: dict[str, float]
    eliminated: bool = False
    elimination_reason: str | None = None


@dataclass
class RoutingDecision:
    """An explainable routing decision: all candidates considered, and why."""

    task_id: str
    chosen_target: str | None
    candidates: list[ScoredCandidate]
    timestamp: float
    reason: str


@dataclass
class ExecutionResult:
    """Outcome of one execution attempt."""

    task_id: str
    target_id: str
    attempt: int
    success: bool
    output: Any = None
    error: str | None = None
    duration_s: float = 0.0
    tokens_used: int = 0


@dataclass
class Event:
    """A single entry in an append-only event log."""

    seq: int
    timestamp: float
    task_id: str | None
    kind: str
    details: dict[str, Any] = field(default_factory=dict)

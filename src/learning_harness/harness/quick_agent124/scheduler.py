"""Priority scheduler with bounded concurrency, timeouts, exponential backoff
retries, circuit-breaker fallback, cancellation, idempotency dedupe, an
explicit task state machine, and an append-only event log.

Execution is modeled as a *deterministic discrete-event simulation* driven by
an injectable ManualClock: no real sleeping or threading is used, so tests
run instantly and reproducibly. "Concurrency" is simulated by tracking, for
each in-flight task, the virtual timestamp at which its (fake) execution
would complete, and advancing the clock to the earliest such timestamp when
no new task can be started.
"""

import heapq
import itertools
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .contracts import ContractRegistry
from .memory import MemoryEntry, MemoryStore
from .models import Event, ExecutionResult, Target, Task, TaskStatus
from .router import Router


class Clock(Protocol):
    def now(self) -> float: ...


class ManualClock:
    """A clock whose value only moves when explicitly told to."""

    def __init__(self, start: float = 0.0) -> None:
        self._t = start

    def now(self) -> float:
        return self._t

    def advance(self, dt: float) -> float:
        if dt < 0:
            raise ValueError("cannot move a ManualClock backwards")
        self._t += dt
        return self._t

    def set(self, t: float) -> float:
        if t < self._t:
            raise ValueError("cannot move a ManualClock backwards")
        self._t = t
        return self._t


class Executor(Protocol):
    def execute(self, task: Task, target: Target, attempt: int, clock: Clock, rng: random.Random) -> ExecutionResult: ...


ExecutorBehavior = Callable[[Task, Target, int, "random.Random"], ExecutionResult]


class LocalFakeExecutor:
    """A deterministic, fully local stand-in executor. Performs NO real I/O or network calls.

    By default it "succeeds" deterministically, with a simulated duration
    derived from the target's base latency and a token cost derived from the
    task payload size. Tests can inject a `behavior` callable to script
    specific outcomes (failures, timeouts, particular token costs) per
    (task_id, attempt).
    """

    def __init__(
        self,
        rng: random.Random | None = None,
        behavior: ExecutorBehavior | None = None,
        base_duration_s: float = 0.2,
    ) -> None:
        self._rng = rng if rng is not None else random.Random(0)
        self._behavior = behavior
        self._base_duration_s = base_duration_s

    def execute(self, task: Task, target: Target, attempt: int, clock: Clock, rng: random.Random | None = None) -> ExecutionResult:
        active_rng = rng if rng is not None else self._rng
        if self._behavior is not None:
            return self._behavior(task, target, attempt, active_rng)

        duration = self._base_duration_s * (1.0 + target.base_latency_ms / 1000.0)
        tokens_used = min(task.token_budget, max(1, len(repr(task.payload))))
        return ExecutionResult(
            task_id=task.task_id,
            target_id=target.target_id,
            attempt=attempt,
            success=True,
            output={"echo": task.payload},
            duration_s=duration,
            tokens_used=tokens_used,
        )


ALLOWED_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    TaskStatus.PENDING: {TaskStatus.QUEUED, TaskStatus.CANCELLED},
    TaskStatus.QUEUED: {TaskStatus.RUNNING, TaskStatus.CANCELLED, TaskStatus.FAILED},
    TaskStatus.RUNNING: {TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.RETRYING, TaskStatus.CANCELLED},
    TaskStatus.RETRYING: {TaskStatus.QUEUED, TaskStatus.CANCELLED},
    TaskStatus.SUCCEEDED: set(),
    TaskStatus.FAILED: set(),
    TaskStatus.CANCELLED: set(),
}


class InvalidTransition(Exception):
    pass


@dataclass
class _TaskRecord:
    task: Task
    status: TaskStatus = TaskStatus.PENDING
    attempt: int = 0
    excluded_targets: set[str] = field(default_factory=set)
    result: ExecutionResult | None = None
    cancel_requested: bool = False
    fail_reason: str | None = None


class Scheduler:
    """Ties the Router and an Executor together into a deterministic engine."""

    def __init__(
        self,
        router: Router,
        executor: Executor,
        clock: ManualClock,
        memory: MemoryStore | None = None,
        contracts: ContractRegistry | None = None,
        max_concurrency: int = 2,
        rng: random.Random | None = None,
    ) -> None:
        self._router = router
        self._executor = executor
        self._clock = clock
        self._memory = memory
        self._contracts = contracts
        self._max_concurrency = max_concurrency
        self._rng = rng if rng is not None else random.Random(0)

        self._records: dict[str, _TaskRecord] = {}
        self._ready_heap: list[tuple[int, float, int, str]] = []  # (-priority, deadline_or_inf, seq, task_id)
        self._retry_heap: list[tuple[float, int, str]] = []  # (ready_time, seq, task_id)
        self._running: dict[str, tuple[float, str]] = {}  # task_id -> (end_time, target_id)
        self._seq_counter = itertools.count()
        self._events: list[Event] = []
        self._event_seq = itertools.count(1)
        self._idempotency: dict[str, str] = {}  # idempotency_key -> task_id

    # ------------------------------------------------------------------ events
    def _log(self, task_id: str | None, kind: str, **details: Any) -> None:
        self._events.append(
            Event(seq=next(self._event_seq), timestamp=self._clock.now(), task_id=task_id, kind=kind, details=details)
        )

    def events(self) -> list[Event]:
        return list(self._events)

    # --------------------------------------------------------------- lifecycle
    def _transition(self, record: _TaskRecord, new_status: TaskStatus) -> None:
        if new_status not in ALLOWED_TRANSITIONS[record.status]:
            raise InvalidTransition(f"{record.task.task_id}: {record.status} -> {new_status} not allowed")
        old = record.status
        record.status = new_status
        self._log(record.task.task_id, "state_change", old=old.value, new=new_status.value)

    def submit(self, task: Task) -> dict[str, Any]:
        """Enqueue a task. Returns a dict describing acceptance / dedupe outcome."""
        if task.idempotency_key is not None and task.idempotency_key in self._idempotency:
            existing_id = self._idempotency[task.idempotency_key]
            existing = self._records[existing_id]
            if existing.status == TaskStatus.SUCCEEDED:
                self._log(task.task_id, "idempotent_short_circuit", existing_task_id=existing_id)
                return {"accepted": False, "reason": "idempotent_short_circuit", "existing_task_id": existing_id}
            if existing.status not in (TaskStatus.FAILED, TaskStatus.CANCELLED):
                self._log(task.task_id, "idempotent_dedup", existing_task_id=existing_id)
                return {"accepted": False, "reason": "idempotent_dedup", "existing_task_id": existing_id}
            # existing failed/cancelled: fall through and allow a fresh submission

        if task.idempotency_key is not None:
            self._idempotency[task.idempotency_key] = task.task_id

        record = _TaskRecord(task=task)
        self._records[task.task_id] = record
        self._transition(record, TaskStatus.QUEUED)
        self._push_ready(record)
        self._log(task.task_id, "submitted", priority=task.priority)
        return {"accepted": True}

    def cancel(self, task_id: str) -> bool:
        record = self._records.get(task_id)
        if record is None:
            return False
        if record.status in (TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED):
            return False
        record.cancel_requested = True
        if record.status in (TaskStatus.QUEUED, TaskStatus.RETRYING, TaskStatus.PENDING):
            record.status = TaskStatus.CANCELLED
            self._log(task_id, "cancelled")
        # if RUNNING, it will be finalized as CANCELLED when it next completes in the event loop
        return True

    def get_status(self, task_id: str) -> TaskStatus:
        return self._records[task_id].status

    def get_result(self, task_id: str) -> ExecutionResult | None:
        return self._records[task_id].result

    # ------------------------------------------------------------- queue utils
    def _push_ready(self, record: _TaskRecord) -> None:
        deadline = record.task.deadline_s if record.task.deadline_s is not None else float("inf")
        heapq.heappush(
            self._ready_heap, (-record.task.priority, deadline, next(self._seq_counter), record.task.task_id)
        )

    def _push_retry(self, record: _TaskRecord, ready_time: float) -> None:
        heapq.heappush(self._retry_heap, (ready_time, next(self._seq_counter), record.task.task_id))

    # ------------------------------------------------------------- persistence
    def _persist(self, entry_type: str, schema_version: int, namespace: str, key: str, value: dict[str, Any], provenance: str) -> None:
        if self._memory is None:
            return
        now = self._clock.now()
        entry = MemoryEntry(
            namespace=namespace,
            key=key,
            entry_type=entry_type,
            schema_version=schema_version,
            value=value,
            provenance=provenance,
            confidence=1.0,
            created_at=now,
            updated_at=now,
        )
        self._memory.put(entry)

    def _persist_routing_decision(self, decision) -> None:
        self._persist(
            "routing_decision",
            1,
            "routing",
            f"{decision.task_id}:{self._clock.now():.6f}:{next(self._seq_counter)}",
            {
                "task_id": decision.task_id,
                "chosen_target": decision.chosen_target,
                "candidates": [
                    {
                        "target_id": c.target_id,
                        "score": c.score,
                        "eliminated": c.eliminated,
                        "elimination_reason": c.elimination_reason,
                    }
                    for c in decision.candidates
                ],
                "timestamp": decision.timestamp,
                "reason": decision.reason,
            },
            "router",
        )

    def _persist_execution_result(self, result: ExecutionResult) -> None:
        self._persist(
            "execution_result",
            1,
            "execution",
            f"{result.task_id}:attempt{result.attempt}",
            {
                "task_id": result.task_id,
                "target_id": result.target_id,
                "attempt": result.attempt,
                "success": result.success,
                "duration_s": result.duration_s,
                "tokens_used": result.tokens_used,
                "error": result.error,
            },
            "scheduler",
        )

    # ------------------------------------------------------------------- loop
    def run_until_idle(self) -> None:
        """Drive the simulation forward until no task can make further progress."""
        while True:
            self._drain_due_retries()

            if self._ready_heap and len(self._running) < self._max_concurrency:
                self._start_next_ready()
                continue

            if self._running:
                self._complete_earliest_running()
                continue

            if self._retry_heap:
                # nothing ready, nothing running: jump the clock to the next retry
                ready_time = self._retry_heap[0][0]
                if ready_time > self._clock.now():
                    self._clock.set(ready_time)
                continue

            break  # nothing ready, nothing running, nothing waiting: idle

    def _drain_due_retries(self) -> None:
        now = self._clock.now()
        while self._retry_heap and self._retry_heap[0][0] <= now:
            _, _, task_id = heapq.heappop(self._retry_heap)
            record = self._records[task_id]
            if record.status == TaskStatus.CANCELLED:
                continue
            self._transition(record, TaskStatus.QUEUED)
            self._push_ready(record)

    def _start_next_ready(self) -> None:
        _, _, _, task_id = heapq.heappop(self._ready_heap)
        record = self._records[task_id]
        if record.status == TaskStatus.CANCELLED:
            return
        if record.status != TaskStatus.QUEUED:
            return  # stale heap entry (e.g. already finalized)

        task = record.task
        if task.deadline_s is not None and self._clock.now() > task.deadline_s:
            record.fail_reason = "deadline_exceeded"
            self._transition(record, TaskStatus.FAILED)
            self._log(task_id, "deadline_exceeded", now=self._clock.now(), deadline=task.deadline_s)
            return

        decision = self._router.route(task, exclude=frozenset(record.excluded_targets))
        self._persist_routing_decision(decision)
        self._log(
            task_id, "routing_decision",
            chosen_target=decision.chosen_target, reason=decision.reason,
            n_candidates=len(decision.candidates),
        )

        if decision.chosen_target is None:
            record.fail_reason = "no_route"
            self._transition(record, TaskStatus.FAILED)
            self._log(task_id, "failed", reason="no_route")
            return

        if record.excluded_targets:
            self._log(task_id, "degraded_to_fallback", target=decision.chosen_target, excluded=sorted(record.excluded_targets))

        target = self._router.get_target(decision.chosen_target)
        self._transition(record, TaskStatus.RUNNING)
        result = self._executor.execute(task, target, record.attempt, self._clock, self._rng)
        end_time = self._clock.now() + max(0.0, result.duration_s)
        self._running[task_id] = (end_time, decision.chosen_target)
        record.result = result  # tentative; finalized in _complete_earliest_running
        self._log(task_id, "execution_started", target=decision.chosen_target, attempt=record.attempt, end_time=end_time)

    def _complete_earliest_running(self) -> None:
        task_id = min(self._running, key=lambda t: self._running[t][0])
        end_time, target_id = self._running.pop(task_id)
        self._clock.set(end_time)
        record = self._records[task_id]
        task = record.task
        result = record.result
        assert result is not None

        if record.cancel_requested:
            self._transition(record, TaskStatus.CANCELLED)
            self._log(task_id, "cancelled_after_run")
            return

        timed_out = result.duration_s > task.timeout_s
        succeeded = result.success and not timed_out
        final_result = result
        if timed_out:
            final_result = ExecutionResult(
                task_id=task.task_id, target_id=target_id, attempt=record.attempt,
                success=False, error="timeout", duration_s=result.duration_s, tokens_used=result.tokens_used,
            )
        record.result = final_result
        self._persist_execution_result(final_result)
        self._router.report_result(target_id, succeeded)
        self._log(task_id, "execution_finished", success=succeeded, target=target_id, attempt=record.attempt)

        if succeeded:
            self._transition(record, TaskStatus.SUCCEEDED)
            self._log(task_id, "succeeded")
            return

        if record.attempt < task.retry_policy.max_retries:
            record.excluded_targets.add(target_id)  # degrade: never retry the same failing target next time
            delay = task.retry_policy.delay_for(record.attempt)
            record.attempt += 1
            self._transition(record, TaskStatus.RETRYING)
            self._push_retry(record, self._clock.now() + delay)
            self._log(task_id, "retry_scheduled", attempt=record.attempt, delay_s=delay, excluded_target=target_id)
        else:
            record.fail_reason = "retries_exhausted"
            self._transition(record, TaskStatus.FAILED)
            self._log(task_id, "failed", reason="retries_exhausted", attempts=record.attempt + 1)

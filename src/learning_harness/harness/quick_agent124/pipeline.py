"""End-to-end pipeline: submit task -> compress context -> route -> schedule/execute
-> persist result through the memory contract -> restore archived originals by ref.

This module also provides `build_default_pipeline`, a factory that wires up a
fully deterministic, in-process demo system (two fake targets, an in-memory
contract-backed memory store, default contracts, and a context compressor)
with no third-party dependencies and no network access.
"""

import random
from dataclasses import dataclass
from typing import Any

from .compression import ApproxWordTokenCounter, BudgetExceededError, ContextCompressor, Message
from .contracts import Contract, ContractRegistry, FieldSpec
from .memory import InMemoryMemoryStore, MemoryStore
from .models import HealthStatus, Task, Target
from .router import Router, ScoringWeights
from .scheduler import LocalFakeExecutor, ManualClock, Scheduler


def register_default_contracts(registry: ContractRegistry) -> None:
    """Register the built-in entry-type contracts used by the router/scheduler/compressor."""

    def _execution_result_cross(payload: dict[str, Any]) -> str | None:
        if payload["success"] and payload.get("error") is not None:
            return "success=True but error is not None"
        if not payload["success"] and not payload.get("error"):
            return "success=False but error is empty/None"
        return None

    registry.register(
        Contract(
            entry_type="execution_result",
            schema_version=1,
            fields={
                "task_id": FieldSpec("task_id", required=True, type=str),
                "target_id": FieldSpec("target_id", required=True, type=str),
                "attempt": FieldSpec("attempt", required=True, type=int, min_value=0),
                "success": FieldSpec("success", required=True, type=bool),
                "duration_s": FieldSpec("duration_s", required=True, type=(int, float), min_value=0.0),
                "tokens_used": FieldSpec("tokens_used", required=True, type=int, min_value=0),
                "error": FieldSpec("error", required=True, type=str, nullable=True),
            },
            cross_field_rules=[_execution_result_cross],
        )
    )

    # v2 adds a required retry_count field (demonstrates schema migration).
    def _execution_result_cross_v2(payload: dict[str, Any]) -> str | None:
        base = _execution_result_cross(payload)
        if base:
            return base
        if payload["retry_count"] < payload["attempt"]:
            return "retry_count cannot be less than attempt"
        return None

    registry.register(
        Contract(
            entry_type="execution_result",
            schema_version=2,
            fields={
                "task_id": FieldSpec("task_id", required=True, type=str),
                "target_id": FieldSpec("target_id", required=True, type=str),
                "attempt": FieldSpec("attempt", required=True, type=int, min_value=0),
                "retry_count": FieldSpec("retry_count", required=True, type=int, min_value=0),
                "success": FieldSpec("success", required=True, type=bool),
                "duration_s": FieldSpec("duration_s", required=True, type=(int, float), min_value=0.0),
                "tokens_used": FieldSpec("tokens_used", required=True, type=int, min_value=0),
                "error": FieldSpec("error", required=True, type=str, nullable=True),
            },
            cross_field_rules=[_execution_result_cross_v2],
        )
    )
    registry.register_migration(
        "execution_result", 1, lambda payload: {**payload, "retry_count": payload["attempt"]}
    )

    registry.register(
        Contract(
            entry_type="routing_decision",
            schema_version=1,
            fields={
                "task_id": FieldSpec("task_id", required=True, type=str),
                "chosen_target": FieldSpec("chosen_target", required=True, type=str, nullable=True),
                "candidates": FieldSpec("candidates", required=True, type=list),
                "timestamp": FieldSpec("timestamp", required=True, type=(int, float), min_value=0.0),
                "reason": FieldSpec("reason", required=True, type=str),
            },
        )
    )

    registry.register(
        Contract(
            entry_type="compressed_content",
            schema_version=1,
            fields={
                "task_id": FieldSpec("task_id", required=True, type=str),
                "source_msg_id": FieldSpec("source_msg_id", required=True, type=str),
                "role": FieldSpec(
                    "role", required=True, type=str, enum={"system", "user", "assistant", "tool"}
                ),
                "original_content": FieldSpec("original_content", required=True, type=str),
                "reason": FieldSpec(
                    "reason", required=True, type=str,
                    enum={"exact_duplicate", "summarized", "dropped_for_budget"},
                ),
            },
        )
    )

    registry.register(
        Contract(
            entry_type="compression_summary",
            schema_version=1,
            fields={
                "task_id": FieldSpec("task_id", required=True, type=str),
                "tokens_before": FieldSpec("tokens_before", required=True, type=int, min_value=0),
                "tokens_after": FieldSpec("tokens_after", required=True, type=int, min_value=0),
                "retention_ratio": FieldSpec(
                    "retention_ratio", required=True, type=(int, float), min_value=0.0, max_value=1.0
                ),
                "dropped_count": FieldSpec("dropped_count", required=True, type=int, min_value=0),
            },
        )
    )


@dataclass
class PipelineResult:
    task_id: str
    accepted: bool
    status: str
    compression_tokens_before: int
    compression_tokens_after: int
    compression_retention_ratio: float
    dropped_count: int
    restored_sample: str | None


class Pipeline:
    """Wires compressor -> scheduler(+router) -> memory into one call path."""

    def __init__(
        self,
        router: Router,
        scheduler: Scheduler,
        memory: MemoryStore,
        contracts: ContractRegistry,
        compressor: ContextCompressor,
        clock: ManualClock,
    ) -> None:
        self.router = router
        self.scheduler = scheduler
        self.memory = memory
        self.contracts = contracts
        self.compressor = compressor
        self.clock = clock

    def submit_and_run(self, task: Task, context_messages: list[Message]) -> PipelineResult:
        try:
            compression = self.compressor.compress(context_messages, task.token_budget, task.task_id)
        except BudgetExceededError:
            # Deterministic refusal: the task is never scheduled/executed, and no
            # critical system/recent-turn content was silently truncated to force a fit.
            return PipelineResult(
                task_id=task.task_id,
                accepted=False,
                status="token_budget_exceeded_protected_content",
                compression_tokens_before=0,
                compression_tokens_after=0,
                compression_retention_ratio=0.0,
                dropped_count=0,
                restored_sample=None,
            )

        from .memory import MemoryEntry

        now = self.clock.now()
        self.memory.put(
            MemoryEntry(
                namespace="compression",
                key=f"{task.task_id}:summary",
                entry_type="compression_summary",
                schema_version=1,
                value={
                    "task_id": task.task_id,
                    "tokens_before": compression.tokens_before,
                    "tokens_after": compression.tokens_after,
                    "retention_ratio": compression.retention_ratio,
                    "dropped_count": len(compression.dropped),
                },
                provenance="context_compressor",
                confidence=1.0,
                created_at=now,
                updated_at=now,
            )
        )

        if compression.tokens_after > task.token_budget:
            return PipelineResult(
                task_id=task.task_id,
                accepted=False,
                status="token_budget_exceeded",
                compression_tokens_before=compression.tokens_before,
                compression_tokens_after=compression.tokens_after,
                compression_retention_ratio=compression.retention_ratio,
                dropped_count=len(compression.dropped),
                restored_sample=None,
            )

        submission = self.scheduler.submit(task)
        if not submission["accepted"]:
            status = submission["reason"]
            existing_id = submission.get("existing_task_id", task.task_id)
            self.scheduler.run_until_idle()
            result = self.scheduler.get_result(existing_id)
            status = "succeeded" if result and result.success else status
        else:
            self.scheduler.run_until_idle()
            final_status = self.scheduler.get_status(task.task_id)
            status = final_status.value

        restored_sample = None
        if compression.refs:
            restored_sample = self.compressor.restore(compression.refs[0].ref_id)

        return PipelineResult(
            task_id=task.task_id,
            accepted=submission["accepted"],
            status=status,
            compression_tokens_before=compression.tokens_before,
            compression_tokens_after=compression.tokens_after,
            compression_retention_ratio=compression.retention_ratio,
            dropped_count=len(compression.dropped),
            restored_sample=restored_sample,
        )


def build_default_pipeline(seed: int = 42, max_concurrency: int = 2) -> Pipeline:
    """Build a fully deterministic, in-memory, no-network demo pipeline."""
    clock = ManualClock(0.0)
    rng = random.Random(seed)

    router = Router(clock, weights=ScoringWeights())
    router.register_target(
        Target(
            target_id="local-fast",
            capabilities=frozenset({"chat", "summarize"}),
            cost_per_1k_tokens=0.5,
            base_latency_ms=50.0,
            health=HealthStatus.HEALTHY,
            load=0.2,
        )
    )
    router.register_target(
        Target(
            target_id="local-cheap",
            capabilities=frozenset({"chat", "summarize", "code"}),
            cost_per_1k_tokens=0.1,
            base_latency_ms=400.0,
            health=HealthStatus.HEALTHY,
            load=0.1,
        )
    )

    contracts = ContractRegistry()
    register_default_contracts(contracts)

    memory = InMemoryMemoryStore(contracts, clock)
    executor = LocalFakeExecutor(rng=rng)
    scheduler = Scheduler(router, executor, clock, memory=memory, contracts=contracts, max_concurrency=max_concurrency, rng=rng)
    counter = ApproxWordTokenCounter()
    compressor = ContextCompressor(counter, memory, clock)

    return Pipeline(router, scheduler, memory, contracts, compressor, clock)

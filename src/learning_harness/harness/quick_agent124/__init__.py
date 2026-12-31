"""quick_agent124: an integrated scheduler+router, contract-enforced memory layer,
and token-budget context compressor, wired together end-to-end.

Public API re-exports for convenience:
    from . import Task, Target, Router, Scheduler, ...
"""

from .compression import (
    ApproxWordTokenCounter,
    BudgetExceededError,
    CompressionResult,
    ContextCompressor,
    Message,
)
from .contracts import (
    Contract,
    ContractRegistry,
    ContractViolation,
    FieldSpec,
    MigrationError,
    ValidationResult,
    VersionConflict,
)
from .memory import InMemoryMemoryStore, JsonFileMemoryStore, MemoryEntry, MemoryStore
from .models import (
    Event,
    ExecutionResult,
    HealthStatus,
    RetryPolicy,
    RoutingDecision,
    ScoredCandidate,
    Sensitivity,
    Target,
    Task,
    TaskStatus,
)
from .pipeline import Pipeline, PipelineResult, build_default_pipeline, register_default_contracts
from .router import Router, ScoringWeights
from .scheduler import LocalFakeExecutor, ManualClock, Scheduler

__all__ = [
    "ApproxWordTokenCounter",
    "BudgetExceededError",
    "CompressionResult",
    "ContextCompressor",
    "Message",
    "Contract",
    "ContractRegistry",
    "ContractViolation",
    "FieldSpec",
    "MigrationError",
    "ValidationResult",
    "VersionConflict",
    "InMemoryMemoryStore",
    "JsonFileMemoryStore",
    "MemoryEntry",
    "MemoryStore",
    "Event",
    "ExecutionResult",
    "HealthStatus",
    "RetryPolicy",
    "RoutingDecision",
    "ScoredCandidate",
    "Sensitivity",
    "Target",
    "Task",
    "TaskStatus",
    "Pipeline",
    "PipelineResult",
    "build_default_pipeline",
    "register_default_contracts",
    "Router",
    "ScoringWeights",
    "LocalFakeExecutor",
    "ManualClock",
    "Scheduler",
]

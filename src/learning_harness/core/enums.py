# enums.py — 集中状态枚举(v5 规范 §21 状态机契约, 禁止非法跳转在 state_machine 校验)
from enum import Enum


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_USER = "waiting_user"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    RECOVERY_PENDING = "recovery_pending"


RUN_TRANSITIONS = {
    RunStatus.QUEUED: {RunStatus.RUNNING},
    RunStatus.RUNNING: {RunStatus.WAITING_APPROVAL, RunStatus.WAITING_USER,
                        RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED,
                        RunStatus.INTERRUPTED},
    RunStatus.WAITING_APPROVAL: {RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED},
    RunStatus.WAITING_USER: {RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED},
    RunStatus.INTERRUPTED: {RunStatus.RECOVERY_PENDING, RunStatus.FAILED},
    RunStatus.RECOVERY_PENDING: {RunStatus.RUNNING, RunStatus.WAITING_APPROVAL, RunStatus.FAILED},
}


class ToolCallStatus(str, Enum):
    PROPOSED = "proposed"
    PERMISSION_DENIED = "permission_denied"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    EXECUTION_INTENDED = "execution_intended"
    EXECUTION_STARTED = "execution_started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    UNCERTAIN = "uncertain"
    VERIFIED = "verified"
    VERIFICATION_FAILED = "verification_failed"


class ProposalStatus(str, Enum):
    DRAFT = "draft"
    VALIDATING = "validating"
    VALIDATION_FAILED = "validation_failed"
    VALIDATED = "validated"
    PENDING_REVIEW = "pending_review"
    REJECTED = "rejected"
    REVISION_REQUESTED = "revision_requested"
    APPROVED = "approved"
    ACTIVE = "active"
    MONITORED = "monitored"
    DEPRECATED = "deprecated"
    ROLLED_BACK = "rolled_back"


class EvidenceLevel(str, Enum):
    E0 = "E0"  # 直接观察
    E1 = "E1"  # 单次推断
    E2 = "E2"  # 重复支持
    E3 = "E3"  # 对照验证
    E4 = "E4"  # 持续验证


class Outcome(str, Enum):
    UNVERIFIED = "unverified"
    TOOL_COMPLETED = "tool_completed"
    DETERMINISTIC_PASSED = "deterministic_passed"
    USER_CONFIRMED = "user_confirmed"
    INDEPENDENT_JUDGE_PASSED = "independent_judge_passed"
    VERIFIED_SUCCESS = "verified_success"


class MemoryItemType(str, Enum):
    # M3 五类规范类型; 旧值保留兼容已存数据(映射见 memory/typing.py)
    FACT = "fact"
    CONVENTION = "convention"
    PROCEDURE = "procedure"
    ERROR_LESSON = "error_lesson"
    PREFERENCE = "preference"
    CONSTRAINT = "constraint"
    HEURISTIC = "heuristic"
    FAILURE_PATTERN = "failure_pattern"

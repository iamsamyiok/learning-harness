# -*- coding: utf-8 -*-
"""errors — 统一错误分类(§40)。错误对象只携带 message_safe, 永不携带密钥。"""
from __future__ import annotations


class HarnessError(Exception):
    code = "HARNESS_ERROR"
    retryable = False

    def __init__(self, message_safe: str, correlation_id: str = "", details: dict | None = None):
        super().__init__(message_safe)
        self.message_safe = message_safe
        self.correlation_id = correlation_id
        self.details = details or {}

    def to_dict(self) -> dict:
        return {"code": self.code, "message_safe": self.message_safe,
                "retryable": self.retryable, "correlation_id": self.correlation_id,
                "details_redacted": self.details}


def _mk(code: str, retryable: bool):
    class _E(HarnessError):
        pass
    _E.code = code
    _E.retryable = retryable
    _E.__name__ = code
    return _E


MODEL_AUTH_ERROR = _mk("MODEL_AUTH_ERROR", False)
MODEL_RATE_LIMIT = _mk("MODEL_RATE_LIMIT", True)
MODEL_QUOTA_EXHAUSTED = _mk("MODEL_QUOTA_EXHAUSTED", False)   # 额度/余额用尽: 重试没有意义
MODEL_TIMEOUT = _mk("MODEL_TIMEOUT", True)
MODEL_UNAVAILABLE = _mk("MODEL_UNAVAILABLE", True)
MODEL_BAD_RESPONSE = _mk("MODEL_BAD_RESPONSE", True)  # 坏 JSON/空 choices 多为渠道瞬时抖动, 可退避重试; 404 等确定性 4xx 在 classify 处关掉重试
MODEL_EMPTY_RESPONSE = _mk("MODEL_EMPTY_RESPONSE", True)  # 空回答: 可降级重试
ACTION_PARSE_ERROR = _mk("ACTION_PARSE_ERROR", False)
ACTION_SCHEMA_ERROR = _mk("ACTION_SCHEMA_ERROR", False)
TOOL_NOT_FOUND = _mk("TOOL_NOT_FOUND", False)
TOOL_PERMISSION_DENIED = _mk("TOOL_PERMISSION_DENIED", False)
TOOL_TIMEOUT = _mk("TOOL_TIMEOUT", False)
TOOL_EXECUTION_ERROR = _mk("TOOL_EXECUTION_ERROR", False)
TOOL_EXECUTION_UNCERTAIN = _mk("TOOL_EXECUTION_UNCERTAIN", False)
APPROVAL_REQUIRED = _mk("APPROVAL_REQUIRED", False)
APPROVAL_EXPIRED = _mk("APPROVAL_EXPIRED", False)
MEMORY_RETRIEVAL_ERROR = _mk("MEMORY_RETRIEVAL_ERROR", True)
PROPOSAL_EVIDENCE_INVALID = _mk("PROPOSAL_EVIDENCE_INVALID", False)
PROPOSAL_CONFLICT = _mk("PROPOSAL_CONFLICT", False)
REGRESSION_FAILED = _mk("REGRESSION_FAILED", False)
BUDGET_EXCEEDED = _mk("BUDGET_EXCEEDED", False)
DATABASE_ERROR = _mk("DATABASE_ERROR", True)
RUN_CANCELLED = _mk("RUN_CANCELLED", False)
RUN_INTERRUPTED = _mk("RUN_INTERRUPTED", False)
RUN_ILLEGAL_TRANSITION = _mk("RUN_ILLEGAL_TRANSITION", False)
BACKUP_INVALID = _mk("BACKUP_INVALID", False)
SECRET_STORE_ERROR = _mk("SECRET_STORE_ERROR", False)

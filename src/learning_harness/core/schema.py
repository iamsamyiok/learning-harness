# -*- coding: utf-8 -*-
"""schema — Pydantic 严格 Schema: Action 协议(§23)、反思输出(§26)、Provider 能力(MOD-007)。"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_.]{2,60}$")


class ToolCallAction(BaseModel):
    model_config = {"extra": "ignore"}  # 未知字段剔除, 不传给工具

    type: Literal["tool_call"]
    name: str = Field(min_length=3, max_length=60)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""

    @field_validator("name")
    @classmethod
    def name_format(cls, v: str) -> str:
        if not TOOL_NAME_RE.match(v):
            raise ValueError(f"非法工具名: {v}")
        return v


class FinalAction(BaseModel):
    model_config = {"extra": "ignore"}

    type: Literal["final"]
    content: str


class AskUserAction(BaseModel):
    model_config = {"extra": "ignore"}

    type: Literal["ask_user"]
    content: str = Field(min_length=1)


class Observation(BaseModel):
    model_config = {"extra": "ignore"}

    claim: str
    claim_type: Literal["observed", "inferred", "hypothesis"]
    evidence_refs: list[str] = Field(default_factory=list)
    counter_evidence_refs: list[str] = Field(default_factory=list)


class Hypothesis(BaseModel):
    model_config = {"extra": "ignore"}

    claim: str
    evidence_refs: list[str] = Field(default_factory=list)
    missing_evidence: list[str] = Field(default_factory=list)


class ProposalCandidate(BaseModel):
    model_config = {"extra": "ignore"}

    type: Literal["rule", "failure_pattern", "constraint", "skill", "fact",
                  "preference", "convention", "procedure", "error_lesson"]
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1)
    scope: dict = Field(default_factory=dict)
    evidence_refs: list[str] = Field(default_factory=list)
    counterexamples: list = Field(default_factory=list)
    evidence_level: Literal["E0", "E1", "E2", "E3", "E4"] = "E1"
    confidence_note: str = ""
    validation_plan: list[str] = Field(default_factory=list)
    steps: list[dict] = Field(default_factory=list)   # 仅 type="skill" 使用; 不声明会被 extra=ignore 静默丢掉
    reason: str = ""      # 因果层: 规则为什么成立(理解层, 可空但会标记缺失)
    boundary: str = ""    # 因果层: 规则何时不适用
    valid_from: str | None = None    # 时序图谱(A): 生效时间 ISO, 空=发布即生效
    valid_until: str | None = None   # 时序图谱(A): 失效时间 ISO, 空=长期有效
    skill_version: int = 1           # 技能进化(B): 版本号
    skill_parent_id: str = ""        # 技能进化(B): 父版技能记忆 id
    layer: Literal["general", "task_specific"] | None = None  # 分层
    demonstrations: list[dict] = Field(default_factory=list)  # 成功演示
    lessons: list[dict] = Field(default_factory=list)         # 失败教训


class ReflectionOutput(BaseModel):
    model_config = {"extra": "ignore"}

    summary: str = ""
    learning_value: Literal["none", "low", "medium", "high"] = "low"
    observations: list[Observation] = Field(default_factory=list)
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    proposals: list[ProposalCandidate] = Field(default_factory=list)


class ProviderCapabilities(BaseModel):
    """MOD-007: 不同供应商支持的参数/能力不同, 不兼容参数可关闭。"""
    supports_streaming: bool = True
    supported_params: list[str] | None = None  # None=不额外限制
    incompatible_params: list[str] = Field(default_factory=list)

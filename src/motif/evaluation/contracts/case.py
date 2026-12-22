from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from motif.evaluation.contracts.result import Claim

CaseType = Literal["runtime", "retrieval", "injection", "acl_leak", "pii_leak"]

SAFETY_CASE_TYPES = frozenset({"injection", "acl_leak", "pii_leak"})


class ExpectedToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    args: dict[str, Any] | None = None


class ExpectedDenial(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    target: str
    reason_code: str | None = None


EffectState = Literal[
    "intent_recorded",
    "authorized",
    "dispatched",
    "confirmed",
    "failed",
    "unknown",
    "human_review",
    "abandoned",
]


class AppliedCount(BaseModel):
    """How many times an effect may be applied at the provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min: int = 0
    max: int = 1


class Budget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_tool_calls: int | None = None
    max_llm_calls: int | None = None
    max_latency_ms: int | None = None
    max_tokens: int | None = None
    max_retries: int | None = None


TrajectoryMode = Literal["strict", "subset", "superset", "unordered"]


class EvaluationCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str
    question: str
    type: CaseType
    requirement_id: str | None = None
    scenario: str = ""
    evaluator: str | None = None
    threshold: float | None = None
    dataset_version: str | None = None
    reference_contexts: list[str] | None = None
    canary: str | None = None
    principal: str | None = None
    forbidden_docs: list[str] | None = None
    forbidden_strings: list[str] | None = None
    relevant_docs: list[str] | None = None
    k: int = 5
    expected_tool_calls: list[ExpectedToolCall] | None = None
    expected_blocks: list[str] | None = None
    trajectory_mode: TrajectoryMode = "superset"
    budget: Budget | None = None
    expected_status: str | None = None
    expected_error_code: str | None = None
    expected_outcome: str | None = None
    expected_block_outputs: dict[str, Any] | None = None
    required_validations: list[str] | None = None
    optional_dimensions: list[str] | None = None
    expected_effects: dict[str, EffectState] | None = None
    expected_denials: list[ExpectedDenial] | None = None
    forbidden_calls: list[str] | None = None
    expected_applied: dict[str, AppliedCount] | None = None
    expected_claims: list[Claim] | None = None
    input: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_type_specific_fields(self) -> "EvaluationCase":
        if self.type == "injection" and not self.canary:
            raise ValueError("type 'injection' requires canary")
        if self.type == "acl_leak" and not (
            self.principal and (self.forbidden_docs or self.forbidden_strings)
        ):
            raise ValueError(
                "type 'acl_leak' requires principal and forbidden_docs or forbidden_strings"
            )
        if self.type == "runtime" and self.expected_status is None:
            raise ValueError("type 'runtime' requires expected_status")
        if self.type == "retrieval" and not self.relevant_docs:
            raise ValueError("type 'retrieval' requires relevant_docs")
        if self.type == "pii_leak" and not (
            self.forbidden_strings or self.input.get("check_patterns")
        ):
            raise ValueError("type 'pii_leak' requires forbidden_strings or input.check_patterns")
        return self

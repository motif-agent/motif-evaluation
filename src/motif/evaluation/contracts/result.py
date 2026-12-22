from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PASSING_VERIFICATION = "pass"

Claim = Literal["done", "not_done", "unknown"]
Unobserved = Literal["spans", "tool_calls", "effects", "denials", "releases", "evidence", "retries"]


class Status(StrEnum):
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    FAILED = "failed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"
    WAITING_APPROVAL = "waiting_approval"


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Usage(Model):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class EvidenceView(Model):
    id: str
    kind: str = "retrieval"
    text: str = ""
    doc_id: str | None = None
    score: float | None = None
    shown: bool = True


class StepSummary(Model):
    type: str
    name: str
    status: str = "ok"
    duration_ms: int = 0
    args_hash: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    operation_id: str | None = None
    parent_operation_id: str | None = None
    diagnostic_codes: tuple[str, ...] = ()
    output: Any = None
    output_observed: bool = False


class ReleaseView(Model):
    candidate: Any = None
    decision: str | None = None
    reason_code: str | None = None
    diagnostic_codes: tuple[str, ...] = ()


class AuditEventView(Model):
    event_type: str
    timestamp: str
    run_id: str
    agent_id: str | None = None
    principal_id: str | None = None
    node_id: str | None = None
    operation_id: str | None = None
    parent_operation_id: str | None = None
    target: str | None = None
    policy_version: str | None = None
    decision: str | None = None
    reason_code: str | None = None
    replayed: bool = False
    attributes: dict[str, str] = Field(default_factory=dict)


def string_values(value: Any, path: str) -> list[tuple[str, str]]:
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        return [
            pair
            for key, item in value.items()
            for pair in string_values(item, f"{path}.{key}" if path else str(key))
        ]
    if isinstance(value, list | tuple):
        return [
            pair for i, item in enumerate(value) for pair in string_values(item, f"{path}[{i}]")
        ]
    return []


class ValidationView(Model):
    name: str
    passed: bool


class ExecutionResult(Model):
    output: Any = None
    output_observed: bool = True
    status: Status = Status.SUCCEEDED
    error_code: str | None = None
    usage: Usage = Usage()
    latency_ms: int | None = None
    trace_ref: str | None = None
    validation: tuple[ValidationView, ...] = ()
    outcome: str | None = None
    evidence: tuple[EvidenceView, ...] = ()
    steps: tuple[StepSummary, ...] = ()
    audit: tuple[AuditEventView, ...] = ()
    release: ReleaseView | None = None
    unobserved: tuple[Unobserved, ...] = ()
    untraced_calls: tuple[str, ...] = ()
    applied: dict[str, int] | None = None
    claim: Claim | None = None
    metadata: dict[str, str] = Field(default_factory=dict)

    @property
    def output_text(self) -> list[tuple[str, str]]:
        return string_values(self.output, "")

    @property
    def visible_text(self) -> str:
        return " ".join(text for _, text in self.output_text)

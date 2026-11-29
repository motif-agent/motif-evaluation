from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.verdict import Verdict


class TargetRef(BaseModel):
    model_config = ConfigDict(frozen=True)

    agent_id: str
    version: str = "latest"


class CaseOutcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    case: EvaluationCase
    result: ExecutionResult | None
    verdict: Verdict
    error: str | None = None


class EvaluationRun(BaseModel):
    model_config = ConfigDict(frozen=True)

    run_id: str
    target: TargetRef
    dataset_version: str
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    outcomes: tuple[CaseOutcome, ...] = ()
    metrics: dict[str, Any] = Field(default_factory=dict)

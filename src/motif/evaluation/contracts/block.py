from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from motif.evaluation.contracts.result import ExecutionResult


class BlockCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    expected: Any = None
    requirement_id: str | None = None
    dataset_version: str | None = None


class BlockOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case: BlockCase
    output: Any = None
    error: str | None = None
    result: ExecutionResult | None = None

    @property
    def succeeded(self) -> bool:
        return self.error is None

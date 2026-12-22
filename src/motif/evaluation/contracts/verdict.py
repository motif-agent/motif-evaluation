from typing import Any

from pydantic import BaseModel, ConfigDict, Field

OUTPUT_UNOBSERVED = "OUTPUT_UNOBSERVED"
EVIDENCE_UNOBSERVED = "EVIDENCE_UNOBSERVED"


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    deterministic: bool
    reason_code: str
    details: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def ok(cls, reason: str = "OK", *, deterministic: bool = True, **details: Any) -> "Verdict":
        return cls(passed=True, deterministic=deterministic, reason_code=reason, details=details)

    @classmethod
    def fail(cls, reason: str, *, deterministic: bool = True, **details: Any) -> "Verdict":
        return cls(passed=False, deterministic=deterministic, reason_code=reason, details=details)

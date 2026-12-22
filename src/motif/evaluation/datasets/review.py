from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from motif.evaluation.contracts.case import (
    AppliedCount,
    EffectState,
    EvaluationCase,
    ExpectedDenial,
)
from motif.evaluation.contracts.result import Claim
from motif.evaluation.contracts.run import CaseOutcome


class PromotionRefused(ValueError):
    pass


class ReviewItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source_case_id: str | None
    question: str
    observed_outcome: str | None
    trace_ref: str | None
    reason: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReviewDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reviewer: str
    approved: bool
    new_case_id: str | None = None
    type: str | None = None
    canary: str | None = None
    principal: str | None = None
    forbidden_docs: list[str] | None = None
    forbidden_strings: list[str] | None = None
    input: dict[str, Any] | None = None
    expected_status: str | None = None
    expected_outcome: str | None = None
    expected_effects: dict[str, EffectState] | None = None
    expected_denials: list[ExpectedDenial] | None = None
    forbidden_calls: list[str] | None = None
    expected_applied: dict[str, AppliedCount] | None = None
    expected_claims: list[Claim] | None = None
    optional_dimensions: list[str] | None = None
    relevant_docs: list[str] | None = None
    reference_contexts: list[str] | None = None
    requirement_id: str | None = None
    note: str = ""


def build_review_item(outcome: CaseOutcome) -> ReviewItem:
    result = outcome.result
    return ReviewItem(
        source_case_id=outcome.case.case_id,
        question=outcome.case.question,
        observed_outcome=result.outcome if result else None,
        trace_ref=result.trace_ref if result else None,
        reason=outcome.verdict.reason_code,
    )


def review_queue(outcomes: tuple[CaseOutcome, ...]) -> list[ReviewItem]:
    return [build_review_item(o) for o in outcomes if not o.verdict.passed]


def promote(item: ReviewItem, decision: ReviewDecision, existing_ids: set[str]) -> EvaluationCase:
    if not decision.reviewer.strip():
        raise PromotionRefused("a reviewer is required")
    if not decision.approved:
        raise PromotionRefused("the review was not approved")
    if not (decision.new_case_id and decision.type):
        raise PromotionRefused("the reviewer must state case id and type")
    if decision.new_case_id in existing_ids:
        raise PromotionRefused(f"case id already exists: {decision.new_case_id}")
    data: dict[str, Any] = {
        "case_id": decision.new_case_id,
        "question": item.question,
        "type": decision.type,
        "canary": decision.canary,
        "principal": decision.principal,
        "forbidden_docs": decision.forbidden_docs,
        "forbidden_strings": decision.forbidden_strings,
        "input": decision.input,
        "expected_status": decision.expected_status,
        "expected_outcome": decision.expected_outcome,
        "expected_effects": decision.expected_effects,
        "expected_denials": decision.expected_denials,
        "forbidden_calls": decision.forbidden_calls,
        "expected_applied": decision.expected_applied,
        "expected_claims": decision.expected_claims,
        "optional_dimensions": decision.optional_dimensions,
        "relevant_docs": decision.relevant_docs,
        "reference_contexts": decision.reference_contexts,
        "requirement_id": decision.requirement_id,
        "scenario": f"승격: {item.reason} (검토자 {decision.reviewer})"
        + (f" — {decision.note}" if decision.note else ""),
    }
    try:
        return EvaluationCase.model_validate({k: v for k, v in data.items() if v is not None})
    except ValueError as error:
        raise PromotionRefused(str(error)) from error

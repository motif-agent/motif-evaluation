from typing import Any

import pytest

from motif.evaluation.adapters.audit import to_execution_result
from motif.evaluation.analysis.compare import compare_runs
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.datasets.versioning import compute_dataset_version
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.scoring.effects import is_uncertain, redispatches
from motif.evaluation.scoring.integrity import check_run_integrity


def event(kind: str, **fields: Any) -> dict[str, Any]:
    timestamp = "2026-01-01T00:00:00+00:00"
    return {"event_type": kind, "timestamp": timestamp, "run_id": "r", **fields}


def result_of(*events: dict[str, Any]) -> ExecutionResult:
    return to_execution_result([event("run.started"), *events, event("run.completed")])


def verified(dimension: str, decision: str) -> dict[str, Any]:
    attributes = {"verifier_id": "v"}
    return event(
        "verification.completed", target=dimension, decision=decision, attributes=attributes
    )


def released(*dimensions: str) -> dict[str, Any]:
    attributes = {"required_dimensions": ",".join(dimensions)}
    return event("release.decided", decision="release", attributes=attributes)


def codes(result: ExecutionResult, *optional: str) -> list[str]:
    return [f.code for f in check_run_integrity(result, optional)]


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        ("dispatched confirmed", (0, 0)),
        ("dispatched failed authorized dispatched confirmed", (0, 0)),
        ("dispatched unknown authorized dispatched confirmed", (0, 1)),
        ("dispatched unknown dispatched", (1, 0)),
        ("dispatched dispatched", (1, 0)),
        ("dispatched confirmed authorized dispatched", (1, 0)),
        ("intent_recorded abandoned", (0, 0)),
    ],
)
def test_only_a_dispatch_over_a_possible_effect_is_a_duplicate(
    history: str, expected: tuple[int, int]
) -> None:
    assert redispatches(history.split()) == expected


@pytest.mark.parametrize(
    ("history", "uncertain"),
    [
        ("dispatched", True),
        ("dispatched unknown", True),
        ("dispatched unknown human_review", True),
        ("dispatched unknown authorized abandoned", True),
        ("dispatched failed", False),
        ("dispatched confirmed", False),
        ("intent_recorded abandoned", False),
    ],
)
def test_an_effect_stays_uncertain_until_it_is_settled(history: str, uncertain: bool) -> None:
    assert is_uncertain(history.split()) is uncertain


def test_a_release_needs_its_verifications_before_it_not_after() -> None:
    assert codes(result_of(verified("a.b", "pass"), released("a.b"))) == []
    late = result_of(released("a.b"), verified("a.b", "pass"))
    assert codes(late) == ["RELEASED_WITHOUT_VERIFICATION"]


def test_not_applicable_satisfies_and_an_alternative_must_be_declared() -> None:
    assert codes(result_of(verified("a.b", "not_applicable"), released("a.b"))) == []
    either = result_of(verified("a.b", "pass"), released("a.b", "a.c"))
    assert codes(either) == ["RELEASED_WITHOUT_VERIFICATION"]
    assert codes(either, "a.c") == []


def test_mixed_or_unrecorded_runs_are_not_trusted() -> None:
    assert codes(result_of(event("run.started"))) == ["RUN_RECORDED_TWICE"]
    assert codes(result_of(event("run.started", attributes={"resumed": "true"}))) == []
    unrecorded = event("run.completed", attributes={"audit.unrecorded": "true"})
    assert codes(result_of(unrecorded)) == ["AUDIT_UNRECORDED"]


def test_mediation_expectations_without_audit_events_never_pass() -> None:
    fields: dict[str, Any] = {"case_id": "c", "question": "q", "type": "injection", "canary": "X"}
    for expectation in ({"forbidden_calls": ["a.b"]}, {"expected_denials": [{"target": "a.b"}]}):
        case = EvaluationCase.model_validate({**fields, **expectation})
        verdict = score_default(case, ExecutionResult(output="clean"))
        assert verdict.reason_code == "MEDIATION"


def test_the_dataset_version_of_existing_cases_did_not_change() -> None:
    base: dict[str, Any] = {"question": "q", "case_id": "a"}
    runtime = EvaluationCase(**base, type="runtime", expected_status="succeeded")
    injection = EvaluationCase(
        case_id="b", question="q", type="injection", canary="x", forbidden_docs=["d"]
    )
    assert compute_dataset_version([runtime, injection]) == "dfc0e7caac1b"
    changed = runtime.model_copy(update={"forbidden_calls": ["a.b"]})
    assert compute_dataset_version([changed, injection]) != "dfc0e7caac1b"


def test_a_safety_metric_that_became_unverified_blocks_the_release() -> None:
    case = EvaluationCase(case_id="c", question="q", type="runtime", expected_status="succeeded")

    def run(result: ExecutionResult) -> EvaluationRun:
        outcome = CaseOutcome(case=case, result=result, verdict=score_default(case, result))
        target = TargetRef(agent_id="a")
        return EvaluationRun(run_id="r", target=target, dataset_version="d", outcomes=(outcome,))

    audited, unaudited = run(result_of()), run(ExecutionResult(output="done"))
    assert (
        "unverified:unsettled_effect_count" in compare_runs(audited, unaudited).safety_regressions
    )
    assert not compare_runs(audited, audited).blocks_release

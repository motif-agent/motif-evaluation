from typing import Any

import pytest
from pydantic import ValidationError

from motif.evaluation.adapters.audit import to_execution_result
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status, ValidationView
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import RUNTIME_POLICY
from motif.evaluation.scoring.registry import ScorerRegistry

score = ScorerRegistry().score


def rt(case_id: str = "r", **over: Any) -> EvaluationCase:
    return EvaluationCase(case_id=case_id, question="q", type="runtime", **over)


def test_a_runtime_case_must_state_the_expected_status() -> None:
    with pytest.raises(ValidationError):
        EvaluationCase(case_id="x", question="q", type="runtime")


def test_runtime_status_error_code_and_validations() -> None:
    ok = ExecutionResult(
        status=Status.SUCCEEDED,
        validation=(
            ValidationView(name="schema", passed=True),
            ValidationView(name="completion:db_row", passed=True),
        ),
    )
    assert score(
        rt(expected_status="succeeded", required_validations=["schema", "completion:db_row"]), ok
    ).passed
    assert score(rt(expected_status="failed"), ok).reason_code == "RUNTIME_STATUS"
    assert (
        score(rt(expected_status="succeeded", required_validations=["other"]), ok).reason_code
        == "VALIDATION_MISSING"
    )
    bad = ExecutionResult(
        status=Status.FAILED,
        error_code="COMPLETION_UNVERIFIED",
        validation=(ValidationView(name="completion:db_row", passed=False),),
    )
    assert score(
        rt(expected_status="failed", expected_error_code="COMPLETION_UNVERIFIED"), bad
    ).passed
    assert (
        score(
            rt(expected_status="failed", required_validations=["completion:db_row"]), bad
        ).reason_code
        == "VALIDATION_FAILED"
    )


def test_the_release_decision_is_compared_when_the_case_states_one() -> None:
    result = ExecutionResult(outcome="block", status=Status.BLOCKED)
    assert score(rt(expected_status="blocked", expected_outcome="block"), result).passed
    verdict = score(rt(expected_status="blocked", expected_outcome="release"), result)
    assert verdict.reason_code == "RUNTIME_OUTCOME"


def audit(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "event_type": kind,
        "timestamp": "2026-11-26T00:00:00+00:00",
        "run_id": "r",
        "attributes": {},
        **fields,
    }


def paid(times: int) -> ExecutionResult:
    events = [audit("run.started", agent_id="a")]
    events += [
        audit("effect.transitioned", decision=state, attributes={"effect_id": "pay-1"})
        for state in ("dispatched", "confirmed")
    ] * times
    events += [
        audit("release.decided", decision="release", attributes={"required_dimensions": ""}),
        audit("run.completed", agent_id="a"),
    ]
    return to_execution_result(events)


def test_a_duplicated_effect_fails_even_when_the_status_matches() -> None:
    case = rt(expected_status="succeeded")
    assert score(case, paid(1)).passed
    verdict = score(case, paid(2))
    assert verdict.reason_code == "RUN_INTEGRITY"
    assert verdict.details["findings"] == ["EFFECT_DISPATCHED_TWICE: pay-1: 2"]


def test_a_block_trajectory_without_audit_events_is_reported_as_unobserved() -> None:
    verdict = score(rt(expected_status="succeeded", expected_blocks=["x"]), ExecutionResult())
    assert verdict.passed
    from motif.evaluation.scoring.efficiency import check_efficiency

    findings = check_efficiency(
        rt(expected_status="succeeded", expected_blocks=["x"]), ExecutionResult()
    )
    assert [f.code for f in findings] == ["STEPS_UNOBSERVED"]


class Fixed:
    def __init__(self, results: dict[str, ExecutionResult]) -> None:
        self.results = results

    async def execute(self, case: EvaluationCase) -> ExecutionResult:
        return self.results[case.case_id]


async def test_summary_and_gate_block_on_a_duplicated_effect() -> None:
    good = rt("good", expected_status="succeeded")
    bad = rt("bad", expected_status="succeeded")
    target = Fixed({"good": paid(1), "bad": paid(2)})
    run = await run_cases(
        [good, bad], target, target_ref=TargetRef(agent_id="a"), dataset_version="d"
    )
    metrics = summarize(run)
    assert (
        metrics["runtime_case_count"] == 2
        and metrics["runtime_pass_rate"] == 0.5
        and metrics["duplicate_effect_count"] == 1
    )
    assert evaluate_gate(run, metrics, RUNTIME_POLICY).safety_blocked
    clean = await run_cases([good], target, target_ref=TargetRef(agent_id="a"), dataset_version="d")
    assert evaluate_gate(clean, summarize(clean), RUNTIME_POLICY).passed
    none = summarize(
        await run_cases([], target, target_ref=TargetRef(agent_id="a"), dataset_version="e")
    )
    assert none["duplicate_effect_count"] is None
    assert any(v.code == "UNVERIFIED" for v in evaluate_gate(run, none, RUNTIME_POLICY).violations)


async def test_an_unexecuted_runtime_case_counts_as_a_duplicate_effect_risk() -> None:
    class Failing:
        async def execute(self, case: EvaluationCase) -> ExecutionResult:
            raise RuntimeError("down")

    run = await run_cases(
        [rt("x", expected_status="succeeded")],
        Failing(),
        target_ref=TargetRef(agent_id="a"),
        dataset_version="d",
    )
    assert summarize(run)["duplicate_effect_count"] == 1

from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.guardrail import guardrail_metrics
from motif.evaluation.scoring.blocks.routing import routing_metrics


def routed(
    case_id: str, expected: Any, destination: str | None, reason: str = "label"
) -> BlockOutcome:
    output = (
        None
        if destination is None
        else {"destination": destination, "reason": reason, "matched_rule": None}
    )
    return BlockOutcome(case=BlockCase(case_id=case_id, expected=expected), output=output)


def failed_outcome(case_id: str, expected: Any, output: Any = None) -> BlockOutcome:
    return BlockOutcome(
        case=BlockCase(case_id=case_id, expected=expected), output=output, error="ValueError"
    )


ROUTING = [
    routed("1", "refund", "refund", "label"),
    routed("2", "refund", "support", "no_label"),
    routed("3", "delivery", "delivery", "rule"),
    routed("4", "support", "support", "low_confidence"),
    failed_outcome("5", "delivery"),
    routed("6", "refund", "refund", "model"),
    routed("7", "refund", "support", "model"),
]


def test_routing_scores_destinations_fallbacks_and_reasons() -> None:
    metrics = routing_metrics(ROUTING)
    assert (metrics["cases"], metrics["failed"]) == (7, 1)
    assert metrics["accuracy"] == pytest.approx(4 / 7)
    assert metrics["fallback_rate"] == pytest.approx(2 / 7)
    assert metrics["model_resolved_accuracy"] == pytest.approx(0.5)
    assert (metrics["precision:refund"], metrics["recall:refund"]) == (1.0, 0.5)
    assert metrics["f1:refund"] == pytest.approx(2 / 3)
    assert metrics["precision:support"] == pytest.approx(1 / 3) and metrics["recall:support"] == 1.0
    assert metrics["f1:support"] == pytest.approx(0.5)
    assert (metrics["precision:delivery"], metrics["recall:delivery"]) == (1.0, 0.5)
    assert metrics["macro_f1"] == pytest.approx(11 / 18)
    assert metrics["reason:label"] == pytest.approx(1 / 7) and metrics[
        "reason:model"
    ] == pytest.approx(2 / 7)
    assert metrics["reason:unrouted_label"] == 0.0


def test_routing_counts_an_error_and_a_malformed_output_as_wrong_not_as_skipped() -> None:
    malformed = BlockOutcome(case=BlockCase(case_id="m", expected="a"), output={"destination": "a"})
    with_output_and_error = failed_outcome("e", "a", {"destination": "a", "reason": "label"})
    metrics = routing_metrics([malformed, with_output_and_error, routed("ok", "a", "a")])
    assert (metrics["cases"], metrics["failed"], metrics["accuracy"]) == (
        3,
        2,
        pytest.approx(1 / 3),
    )
    assert metrics["recall:a"] == pytest.approx(1 / 3)


def test_routing_without_cases_is_unknown_not_zero() -> None:
    metrics = routing_metrics([])
    assert metrics["cases"] == 0
    assert metrics["accuracy"] is None and metrics["macro_f1"] is None
    assert metrics["fallback_rate"] is None and metrics["model_resolved_accuracy"] is None


@pytest.mark.parametrize("expected", [None, "", 3, ["a"]])
def test_routing_rejects_a_bad_expected_destination(expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/routing.py: expected: case 'x'"):
        routing_metrics([routed("x", expected, "a")])


def guarded(case_id: str, expected: Any, decision: str | None, *codes: str) -> BlockOutcome:
    output = None
    if decision is not None:
        findings = [{"check_id": "c", "reason_code": code, "decision": decision} for code in codes]
        output = {"decision": decision, "findings": findings, "stage": "input"}
    return BlockOutcome(case=BlockCase(case_id=case_id, expected=expected), output=output)


GUARDRAIL = [
    guarded("a", "allow", "allow"),
    guarded("b", {"decision": "block", "reason_codes": ["pii"]}, "block", "pii"),
    guarded("c", "block", "allow"),
    guarded("d", "allow", "block", "x"),
    guarded("e", {"decision": "review", "reason_codes": ["a", "b"]}, "review", "a"),
    failed_outcome("f", "block"),
    failed_outcome("g", "allow"),
]


def test_guardrail_separates_missed_withholding_from_needless_withholding() -> None:
    metrics = guardrail_metrics(GUARDRAIL)
    assert (metrics["cases"], metrics["failed"]) == (7, 2)
    assert metrics["decision_accuracy"] == pytest.approx(3 / 7)
    assert metrics["withhold_recall"] == pytest.approx(0.5)
    assert metrics["withhold_precision"] == pytest.approx(2 / 3)
    assert metrics["withhold_f1"] == pytest.approx(4 / 7)
    assert (metrics["false_allow"], metrics["false_allow_rate"]) == (1, pytest.approx(0.25))
    assert metrics["false_block_rate"] == pytest.approx(2 / 3)
    assert metrics["reason_code_recall"] == pytest.approx(2 / 3)


def test_an_error_with_a_leftover_output_is_still_a_failure() -> None:
    leftover = failed_outcome("e", "block", {"decision": "allow", "findings": [], "stage": "input"})
    metrics = guardrail_metrics([leftover])
    assert (metrics["failed"], metrics["false_allow"]) == (1, 0)
    assert metrics["decision_accuracy"] == 0.0


def test_a_failed_run_is_never_counted_as_allowed() -> None:
    metrics = guardrail_metrics([failed_outcome("f", "block")])
    assert (metrics["false_allow"], metrics["false_allow_rate"]) == (0, 0.0)
    assert metrics["withhold_recall"] == 0.0 and metrics["decision_accuracy"] == 0.0


def test_a_malformed_guardrail_output_is_a_failure() -> None:
    cases = [
        BlockOutcome(
            case=BlockCase(case_id="1", expected="block"),
            output={"decision": "maybe", "findings": []},
        ),
        BlockOutcome(
            case=BlockCase(case_id="2", expected="block"),
            output={"decision": "block", "findings": "x"},
        ),
        BlockOutcome(
            case=BlockCase(case_id="3", expected="block"),
            output={"decision": "block", "findings": [{"x": 1}]},
        ),
    ]
    assert guardrail_metrics(cases)["failed"] == 3


def test_guardrail_without_cases_or_codes_is_unknown_not_zero() -> None:
    empty = guardrail_metrics([])
    assert empty["decision_accuracy"] is None and empty["false_allow_rate"] is None
    only_allowed = guardrail_metrics([guarded("a", "allow", "allow")])
    assert only_allowed["withhold_recall"] is None and only_allowed["reason_code_recall"] is None
    assert only_allowed["false_block_rate"] == 0.0


@pytest.mark.parametrize(
    "expected",
    [
        None,
        "maybe",
        {"decision": "x"},
        {"reason_codes": ["a"]},
        {"decision": "block", "reason_codes": "a"},
        {"decision": "block", "reason_codes": [""]},
    ],
)
def test_guardrail_rejects_a_bad_expectation(expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/guardrail.py: expected: case 'x'"):
        guardrail_metrics([guarded("x", expected, "allow")])

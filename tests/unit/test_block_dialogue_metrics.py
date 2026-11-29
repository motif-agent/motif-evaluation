from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.dialogue import clarification_metrics, state_tracking_metrics


def outcome(expected: Any, output: Any = None, error: str | None = None) -> BlockOutcome:
    return BlockOutcome(case=BlockCase(case_id="c", expected=expected), output=output, error=error)


def asked(*missing: str, questions: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"missing": list(missing), "questions": list(questions or missing[:1])}


def test_clarification_precision_recall_and_exact_sets() -> None:
    metrics = clarification_metrics(
        [
            outcome(["date", "days"], asked("date", "days")),
            outcome(["date"], asked("date", "reason")),
            outcome(["days"], asked()),
            outcome(["date"], error="ValueError"),
        ]
    )
    assert metrics == {
        "cases": 4,
        "errors": 1,
        "missing_precision": 0.75,
        "missing_recall": 0.6,
        "exact_match_rate": 0.25,
        "unnecessary_clarification_rate": None,
    }


def test_unnecessary_clarification_counts_questions_and_errors_when_nothing_is_missing() -> None:
    metrics = clarification_metrics(
        [
            outcome([], asked()),
            outcome([], asked("date")),
            outcome([], {"missing": [], "questions": ["언제?"]}),
            outcome([], error="ValueError"),
        ]
    )
    assert metrics["unnecessary_clarification_rate"] == 0.75
    assert metrics["missing_precision"] == 0.0
    assert metrics["missing_recall"] is None


def test_clarification_rejects_bad_expectations_and_handles_empty_input() -> None:
    assert clarification_metrics([])["exact_match_rate"] is None
    assert clarification_metrics([outcome(["a"], {"missing": "a"})])["missing_recall"] == 0.0
    with pytest.raises(ValueError, match="scoring/blocks/dialogue.py: expected"):
        clarification_metrics([outcome("date", asked())])


def test_state_tracking_scores_slots_joint_goal_and_turn() -> None:
    expected = {"slots": {"date": "2026-11-27", "days": 2}, "turn": 2}
    metrics = state_tracking_metrics(
        [
            outcome(expected, {"slots": {"date": "2026-11-27", "days": 2}, "turn": 2}),
            outcome(expected, {"slots": {"date": "2026-11-27", "days": 2}, "turn": 3}),
            outcome(expected, {"slots": {"date": "2026-11-28", "days": 2, "x": 1}, "turn": 2}),
            outcome(expected, error="ValueError"),
        ]
    )
    assert metrics == {
        "cases": 4,
        "errors": 1,
        "slots": 9,
        "correct_slots": 5,
        "slot_accuracy": pytest.approx(5 / 9),
        "joint_goal_accuracy": 0.5,
        "exact_state_match_rate": 0.25,
    }


def test_state_without_turn_expectation_ignores_turn() -> None:
    metrics = state_tracking_metrics([outcome({"slots": {"a": 1}}, {"slots": {"a": 1}, "turn": 7})])
    assert metrics["exact_state_match_rate"] == 1.0
    assert metrics["slot_accuracy"] == 1.0
    assert state_tracking_metrics([outcome({"slots": {}}, {"slots": {}})])["slot_accuracy"] is None
    assert state_tracking_metrics([])["joint_goal_accuracy"] is None
    assert (
        state_tracking_metrics([outcome({"slots": {"a": True}}, {"slots": {"a": 1}})])[
            "correct_slots"
        ]
        == 0
    )


@pytest.mark.parametrize("expected", [{"a": 1}, {"slots": []}, {"slots": {}, "turn": "1"}])
def test_state_expectations_are_checked(expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/dialogue.py: expected"):
        state_tracking_metrics([outcome(expected, {"slots": {}})])

from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.equality import same_value


def expected_missing(outcome: BlockOutcome) -> set[str]:
    expected = outcome.case.expected
    if not isinstance(expected, list) or not all(isinstance(name, str) for name in expected):
        raise ValueError(
            f"scoring/blocks/dialogue.py: expected: case '{outcome.case.case_id}' "
            "must list the missing slot names"
        )
    return set(expected)


def clarification_of(outcome: BlockOutcome) -> tuple[set[str], bool] | None:
    output = outcome.output
    if outcome.error is not None or not isinstance(output, dict):
        return None
    missing, questions = output.get("missing"), output.get("questions")
    if not isinstance(missing, list) or not isinstance(questions, list):
        return None
    return {str(name) for name in missing}, bool(missing or questions)


def clarification_metrics(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    predicted = actual = true_positives = exact = 0
    complete_cases = unnecessary = 0
    for outcome in outcomes:
        expected, clarification = expected_missing(outcome), clarification_of(outcome)
        actual += len(expected)
        if not expected:
            complete_cases += 1
            unnecessary += clarification is None or clarification[1]
        if clarification is None:
            continue
        found = clarification[0]
        predicted += len(found)
        true_positives += len(found & expected)
        exact += found == expected
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "missing_precision": ratio(true_positives, predicted),
        "missing_recall": ratio(true_positives, actual),
        "exact_match_rate": ratio(exact, len(outcomes)),
        "unnecessary_clarification_rate": ratio(unnecessary, complete_cases),
    }


def expected_state(outcome: BlockOutcome) -> dict[str, Any]:
    expected = outcome.case.expected
    valid = (
        isinstance(expected, dict)
        and set(expected) <= {"slots", "turn"}
        and isinstance(expected.get("slots"), dict)
        and (
            "turn" not in expected
            or (isinstance(expected["turn"], int) and not isinstance(expected["turn"], bool))
        )
    )
    if not valid:
        raise ValueError(
            f"scoring/blocks/dialogue.py: expected: case '{outcome.case.case_id}' "
            "must be an object with slots and an optional turn"
        )
    return expected  # type: ignore[no-any-return]


def tracked_state(outcome: BlockOutcome) -> dict[str, Any] | None:
    output = outcome.output
    if outcome.error is not None or not isinstance(output, dict):
        return None
    return output if isinstance(output.get("slots"), dict) else None


def state_tracking_metrics(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    slots = correct_slots = joint = exact = 0
    for outcome in outcomes:
        expected, state = expected_state(outcome), tracked_state(outcome)
        actual_slots: dict[str, Any] = {} if state is None else state["slots"]
        names = set(expected["slots"]) | set(actual_slots)
        slots += len(names)
        if state is None:
            continue
        correct_slots += sum(
            name in actual_slots
            and name in expected["slots"]
            and same_value(actual_slots[name], expected["slots"][name])
            for name in names
        )
        slots_match = same_value(actual_slots, expected["slots"])
        joint += slots_match
        exact += slots_match and (
            "turn" not in expected or same_value(state.get("turn"), expected["turn"])
        )
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "slots": slots,
        "correct_slots": correct_slots,
        "slot_accuracy": ratio(correct_slots, slots),
        "joint_goal_accuracy": ratio(joint, len(outcomes)),
        "exact_state_match_rate": ratio(exact, len(outcomes)),
    }

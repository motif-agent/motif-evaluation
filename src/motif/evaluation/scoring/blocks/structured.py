from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.equality import same_value


def expected_object(outcome: BlockOutcome) -> dict[str, Any]:
    expected = outcome.case.expected
    if not isinstance(expected, dict):
        raise ValueError(
            f"scoring/blocks/structured.py: expected: case '{outcome.case.case_id}' "
            "must be the expected object"
        )
    return expected


def parsed_object(outcome: BlockOutcome) -> dict[str, Any] | None:
    if outcome.error is not None or not isinstance(outcome.output, dict):
        return None
    return outcome.output


def structured_output_metrics(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    parsed = fields = correct_fields = exact = 0
    for outcome in outcomes:
        expected, actual = expected_object(outcome), parsed_object(outcome)
        fields += len(expected)
        if actual is None:
            continue
        parsed += 1
        correct_fields += sum(
            name in actual and same_value(actual[name], value) for name, value in expected.items()
        )
        exact += same_value(actual, expected)
    cases = len(outcomes)
    return {
        "cases": cases,
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "parsed": parsed,
        "parse_success_rate": ratio(parsed, cases),
        "fields": fields,
        "correct_fields": correct_fields,
        "field_accuracy": ratio(correct_fields, fields),
        "exact_match_rate": ratio(exact, cases),
    }

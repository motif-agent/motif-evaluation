from collections.abc import Sequence
from decimal import Decimal, InvalidOperation
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome


def finite_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, str | int | float | Decimal):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def expected_number(outcome: BlockOutcome) -> Decimal:
    number = finite_decimal(outcome.case.expected)
    if number is None:
        raise ValueError(
            f"scoring/blocks/numeric.py: expected: case '{outcome.case.case_id}' "
            "must be a finite number"
        )
    return number


def calculation_accuracy(
    outcomes: Sequence[BlockOutcome], *, tolerance: Decimal | None = None
) -> dict[str, float | int | None]:
    if tolerance is not None and (not tolerance.is_finite() or tolerance < 0):
        raise ValueError("scoring/blocks/numeric.py: tolerance: must be a non-negative number")
    correct = 0
    for outcome in outcomes:
        expected = expected_number(outcome)
        actual = None if outcome.error is not None else finite_decimal(outcome.output)
        if actual is None:
            continue
        if tolerance is None:
            correct += actual == expected
        else:
            correct += abs(actual - expected) <= tolerance
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "correct": correct,
        "accuracy": ratio(correct, len(outcomes)),
    }

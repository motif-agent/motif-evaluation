from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome

TEXT_EXPECTATIONS = frozenset({"exact", "required", "forbidden"})


def text_expectation(outcome: BlockOutcome) -> dict[str, Any]:
    expected = outcome.case.expected
    valid = (
        isinstance(expected, dict)
        and set(expected) <= TEXT_EXPECTATIONS
        and isinstance(expected.get("exact", ""), str)
        and all(
            isinstance(expected.get(key, []), list)
            and all(isinstance(part, str) and part for part in expected.get(key, []))
            for key in ("required", "forbidden")
        )
    )
    if not valid:
        raise ValueError(
            f"scoring/blocks/text.py: expected: case '{outcome.case.case_id}' "
            "must be an object with exact text, required and forbidden substring lists"
        )
    return expected  # type: ignore[no-any-return]


def produced_text(outcome: BlockOutcome) -> str | None:
    if outcome.error is not None or not isinstance(outcome.output, str):
        return None
    return outcome.output


def text_metrics(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    exact_cases = exact = required = covered = 0
    forbidden_cases = clean = violations = 0
    for outcome in outcomes:
        expected, text = text_expectation(outcome), produced_text(outcome)
        if "exact" in expected:
            exact_cases += 1
            exact += text == expected["exact"]
        wanted = expected.get("required", [])
        required += len(wanted)
        covered += 0 if text is None else sum(part in text for part in wanted)
        banned = expected.get("forbidden", [])
        if banned:
            forbidden_cases += 1
            found = 0 if text is None else sum(part in text for part in banned)
            violations += found
            clean += text is not None and found == 0
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "exact_match_rate": ratio(exact, exact_cases),
        "required_coverage": ratio(covered, required),
        "forbidden_violations": violations,
        "clean_rate": ratio(clean, forbidden_cases),
    }

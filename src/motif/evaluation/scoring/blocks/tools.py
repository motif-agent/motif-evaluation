from collections.abc import Sequence

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.equality import same_value

RESULT = "result"


def tool_dispatch_metrics(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    succeeded = result_cases = matched = 0
    for outcome in outcomes:
        expected = outcome.case.expected
        if expected is not None and (not isinstance(expected, dict) or set(expected) - {RESULT}):
            raise ValueError(
                f"scoring/blocks/tools.py: expected: case '{outcome.case.case_id}' "
                "must be empty or an object with only 'result'"
            )
        succeeded += outcome.error is None
        if expected is not None and RESULT in expected:
            result_cases += 1
            matched += outcome.error is None and same_value(outcome.output, expected[RESULT])
    return {
        "cases": len(outcomes),
        "errors": len(outcomes) - succeeded,
        "success_rate": ratio(succeeded, len(outcomes)),
        "result_match_rate": ratio(matched, result_cases),
    }

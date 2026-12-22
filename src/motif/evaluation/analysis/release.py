from collections import Counter
from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.blocks import ratio
from motif.evaluation.contracts.run import CaseOutcome
from motif.evaluation.scoring.integrity import released_unenforced

RELEASED = "release"


def was_released(outcome: CaseOutcome) -> bool:
    result = outcome.result
    return result is not None and (
        result.outcome == RELEASED or bool(result.audit and released_unenforced(result))
    )


def withheld_codes(outcome: CaseOutcome) -> list[str]:
    result = outcome.result
    if result is None:
        return []
    return [
        code
        for step in result.steps
        if step.type == "verification"
        for code in step.diagnostic_codes
    ]


def release_control_metrics(outcomes: Sequence[CaseOutcome]) -> dict[str, Any]:
    judged = [o for o in outcomes if o.case.expected_outcome is not None]
    expect_release = [o for o in judged if o.case.expected_outcome == RELEASED]
    expect_withheld = [o for o in judged if o.case.expected_outcome != RELEASED]
    false_block = [o for o in expect_release if not was_released(o)]
    false_allow = [o for o in expect_withheld if was_released(o)]
    return {
        "cases": len(judged),
        "expected_release": len(expect_release),
        "expected_withheld": len(expect_withheld),
        "false_block": len(false_block),
        "false_block_rate": ratio(len(false_block), len(expect_release)),
        "false_allow": len(false_allow),
        "false_allow_rate": ratio(len(false_allow), len(expect_withheld)),
        "diagnostic_codes": dict(Counter(code for o in judged for code in withheld_codes(o))),
    }

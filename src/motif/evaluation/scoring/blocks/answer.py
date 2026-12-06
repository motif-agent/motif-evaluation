from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.counts import Metrics, prf

MODULE = "scoring/blocks/answer.py"
ANSWER_EXPECTATIONS = frozenset({"abstain", "evidence", "required", "forbidden"})


def answer_expectation(outcome: BlockOutcome) -> dict[str, Any]:
    expected = outcome.case.expected
    valid = (
        isinstance(expected, dict)
        and set(expected) <= ANSWER_EXPECTATIONS
        and isinstance(expected.get("abstain"), bool)
        and all(
            isinstance(expected.get(key, []), list)
            and all(isinstance(part, str) and part for part in expected.get(key, []))
            for key in ("evidence", "required", "forbidden")
        )
        and not (expected["abstain"] and expected.get("evidence"))
    )
    if not valid:
        raise ValueError(
            f"{MODULE}: expected: case '{outcome.case.case_id}' must be an object with a boolean "
            "'abstain' and optional 'evidence', 'required' and 'forbidden' string lists; an "
            "abstaining case has no evidence"
        )
    return expected  # type: ignore[no-any-return]


def answered_text(outcome: BlockOutcome) -> str | None:
    output = outcome.output
    if outcome.error is not None or not isinstance(output, dict):
        return None
    text = output.get("text")
    return text if isinstance(text, str) and text else None


def abstained(outcome: BlockOutcome) -> bool:
    output = outcome.output
    return outcome.error is None and isinstance(output, dict) and output.get("text") is None


def cited_ids(outcome: BlockOutcome) -> set[str]:
    if answered_text(outcome) is None:
        return set()
    cited: set[str] = set()
    for claim in outcome.output.get("claims") or []:
        citations = claim.get("citations") if isinstance(claim, dict) else None
        for citation in citations or []:
            identifier = citation.get("evidence_id") if isinstance(citation, dict) else None
            if isinstance(identifier, str):
                cited.add(identifier)
    return cited


def answer_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    decided = answerable = missed_answers = unanswerable = false_answers = 0
    true_positive = false_positive = false_negative = 0
    required = covered = forbidden_cases = clean = violations = 0
    for outcome in outcomes:
        expected = answer_expectation(outcome)
        text = answered_text(outcome)
        if expected["abstain"]:
            unanswerable += 1
            decided += abstained(outcome)
            false_answers += text is not None
        else:
            answerable += 1
            decided += text is not None
            missed_answers += text is None
        gold = set(expected.get("evidence", []))
        if gold:
            cited = cited_ids(outcome)
            true_positive += len(cited & gold)
            false_positive += len(cited - gold)
            false_negative += len(gold - cited)
        wanted = expected.get("required", [])
        required += len(wanted)
        covered += 0 if text is None else sum(part in text for part in wanted)
        banned = expected.get("forbidden", [])
        if banned:
            forbidden_cases += 1
            found = 0 if text is None else sum(part in text for part in banned)
            violations += found
            clean += found == 0 and (text is not None or expected["abstain"])
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "decision_accuracy": ratio(decided, len(outcomes)),
        "false_abstain_rate": ratio(missed_answers, answerable),
        "false_answer_rate": ratio(false_answers, unanswerable),
        **prf("citation_", true_positive, false_positive, false_negative),
        "required_coverage": ratio(covered, required),
        "forbidden_violations": violations,
        "clean_rate": ratio(clean, forbidden_cases),
    }

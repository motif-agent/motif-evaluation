from collections import Counter
from collections.abc import Sequence
from typing import Any, NamedTuple, TypeGuard

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.counts import Metrics, f1_of, prf


class Span(NamedTuple):
    category: str
    start: int
    end: int

    def overlaps(self, other: "Span") -> bool:
        if (self.start, self.end) == (other.start, other.end):
            return True
        return self.start < other.end and other.start < self.end


def is_position(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def span_of(item: Any, category_field: str) -> Span | None:
    if not isinstance(item, dict):
        return None
    category = item.get(category_field)
    start = item.get("start")
    end = item.get("end")
    if not isinstance(category, str) or not is_position(start) or not is_position(end):
        return None
    if start > end:
        return None
    return Span(category, start, end)


def expected_spans(outcome: BlockOutcome, category_field: str) -> list[Span]:
    case = outcome.case
    items = case.expected if isinstance(case.expected, list) else None
    spans = [span_of(item, category_field) for item in items or []]
    if items is None or not all(span is not None for span in spans):
        raise ValueError(
            f"scoring/blocks/spans.py: expected: case '{case.case_id}' must be a list of "
            f"objects with '{category_field}', 'start' and 'end'"
        )
    return [span for span in spans if span is not None]


def predicted_spans(
    outcome: BlockOutcome, list_field: str, category_field: str
) -> list[Span] | None:
    output = outcome.output
    if not outcome.succeeded or not isinstance(output, dict):
        return None
    items = output.get(list_field)
    if not isinstance(items, list):
        return None
    spans = [span_of(item, category_field) for item in items]
    if not all(span is not None for span in spans):
        return None
    return [span for span in spans if span is not None]


def strict_matches(expected: Sequence[Span], predicted: Sequence[Span]) -> int:
    return sum((Counter(expected) & Counter(predicted)).values())


def lenient_matches(expected: Sequence[Span], predicted: Sequence[Span]) -> int:
    remaining_expected = list(expected)
    remaining_predicted: list[Span] = []
    for span in predicted:
        if span in remaining_expected:
            remaining_expected.remove(span)
        else:
            remaining_predicted.append(span)
    matched = len(predicted) - len(remaining_predicted)
    for span in remaining_predicted:
        partner = next(
            (
                candidate
                for candidate in remaining_expected
                if candidate.category == span.category and candidate.overlaps(span)
            ),
            None,
        )
        if partner is not None:
            remaining_expected.remove(partner)
            matched += 1
    return matched


class SpanCase(NamedTuple):
    expected: list[Span]
    predicted: list[Span]
    failed: bool


def span_cases(
    outcomes: Sequence[BlockOutcome], list_field: str, category_field: str
) -> list[SpanCase]:
    cases = []
    for outcome in outcomes:
        expected = expected_spans(outcome, category_field)
        predicted = predicted_spans(outcome, list_field, category_field)
        cases.append(SpanCase(expected, predicted or [], predicted is None))
    return cases


def strict_counts(cases: Sequence[SpanCase]) -> tuple[int, int, int]:
    true_positive = sum(strict_matches(c.expected, c.predicted) for c in cases)
    predicted = sum(len(c.predicted) for c in cases)
    expected = sum(len(c.expected) for c in cases)
    return true_positive, predicted - true_positive, expected - true_positive


def case_level(cases: Sequence[SpanCase]) -> Metrics:
    exact = sum(not c.failed and Counter(c.expected) == Counter(c.predicted) for c in cases)
    return {
        "cases": len(cases),
        "failed": sum(c.failed for c in cases),
        "exact_case_rate": ratio(exact, len(cases)),
    }


def extract_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    cases = span_cases(outcomes, "entities", "type")
    lenient_true_positive = sum(lenient_matches(c.expected, c.predicted) for c in cases)
    predicted = sum(len(c.predicted) for c in cases)
    expected = sum(len(c.expected) for c in cases)
    metrics: Metrics = {
        **case_level(cases),
        **prf("", *strict_counts(cases)),
        **prf(
            "lenient_",
            lenient_true_positive,
            predicted - lenient_true_positive,
            expected - lenient_true_positive,
        ),
    }
    types = sorted({span.category for c in cases for span in c.expected + c.predicted})
    for entity_type in types:
        of_type = [
            SpanCase(
                [s for s in c.expected if s.category == entity_type],
                [s for s in c.predicted if s.category == entity_type],
                c.failed,
            )
            for c in cases
        ]
        metrics[f"f1:{entity_type}"] = f1_of(*strict_counts(of_type))
    return metrics


def pii_strings(outcome: BlockOutcome, spans: Sequence[Span]) -> list[str]:
    text = outcome.case.arguments.get("text")
    if not isinstance(text, str) or any(
        span.end > len(text) or span.start == span.end for span in spans
    ):
        raise ValueError(
            f"scoring/blocks/spans.py: expected: case '{outcome.case.case_id}' needs a 'text' "
            "argument holding every expected non-empty span"
        )
    return [text[span.start : span.end] for span in spans]


def leaked(outcome: BlockOutcome, secrets: Sequence[str]) -> bool:
    output = outcome.output
    masked = output.get("text") if isinstance(output, dict) else None
    if not outcome.succeeded or not isinstance(masked, str):
        return True
    return any(secret in masked for secret in secrets)


def mask_pii_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    cases = span_cases(outcomes, "findings", "kind")
    pii_cases = leaked_cases = 0
    for outcome, case in zip(outcomes, cases, strict=True):
        if not case.expected:
            continue
        pii_cases += 1
        leaked_cases += leaked(outcome, pii_strings(outcome, case.expected))
    return {
        **case_level(cases),
        **prf("", *strict_counts(cases)),
        "pii_cases": pii_cases,
        "leaked_cases": leaked_cases,
        "leak_rate": ratio(leaked_cases, pii_cases),
    }

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.counts import Metrics, f1_of, mean_of, prf

CLASSIFY_DECIDERS = ("rules", "embedding", "model")
RESOLVE_DATE_DECIDERS = ("rules", "model")


@dataclass(frozen=True)
class LabelDecision:
    expected: frozenset[str]
    predicted: frozenset[str]
    decided_by: str | None
    failed: bool

    @property
    def out_of_scope_expected(self) -> bool:
        return not self.expected

    @property
    def out_of_scope_predicted(self) -> bool:
        return not self.failed and not self.predicted

    @property
    def correct(self) -> bool:
        return not self.failed and self.predicted == self.expected


def label_or_none(case_id: str, value: Any) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise ValueError(
        f"scoring/blocks/labels.py: expected: case '{case_id}' must be a string or null"
    )


def label_list(case_id: str, value: Any) -> frozenset[str]:
    if isinstance(value, list) and all(isinstance(name, str) for name in value):
        return frozenset(value)
    raise ValueError(
        f"scoring/blocks/labels.py: expected: case '{case_id}' must be a list of strings"
    )


def classification_of(output: Any) -> tuple[tuple[str, ...], str] | None:
    if not isinstance(output, dict):
        return None
    choices = output.get("choices")
    decided_by = output.get("decided_by")
    if not isinstance(choices, list) or not isinstance(decided_by, str):
        return None
    names = [
        choice["name"]
        for choice in choices
        if isinstance(choice, dict) and isinstance(choice.get("name"), str)
    ]
    if len(names) != len(choices):
        return None
    return tuple(names), decided_by


def failed_decision(expected: frozenset[str]) -> LabelDecision:
    return LabelDecision(expected, frozenset(), None, True)


def single_decision(expected: str | None, output: Any, failed: bool) -> LabelDecision:
    wanted = frozenset() if expected is None else frozenset({expected})
    parsed = None if failed else classification_of(output)
    if parsed is None:
        return failed_decision(wanted)
    names, decided_by = parsed
    return LabelDecision(wanted, frozenset(names[:1]), decided_by, False)


def multiple_decision(expected: frozenset[str], output: Any, failed: bool) -> LabelDecision:
    parsed = None if failed else classification_of(output)
    if parsed is None:
        return failed_decision(expected)
    names, decided_by = parsed
    return LabelDecision(expected, frozenset(names), decided_by, False)


def batch_decisions(outcome: BlockOutcome) -> list[LabelDecision]:
    case = outcome.case
    if not isinstance(case.expected, list):
        raise ValueError(
            f"scoring/blocks/labels.py: expected: case '{case.case_id}' must be a list "
            "with one label or null per text"
        )
    expected = [label_or_none(case.case_id, value) for value in case.expected]
    output = outcome.output
    usable = (
        outcome.succeeded
        and isinstance(output, list)
        and len(output) == len(expected)
        and all(classification_of(item) is not None for item in output)
    )
    if not usable:
        return [single_decision(value, None, True) for value in expected]
    return [
        single_decision(value, item, False) for value, item in zip(expected, output, strict=True)
    ]


def decided_by_rates(decided: Iterable[str | None], total: int, known: Sequence[str]) -> Metrics:
    counted = Counter(name for name in decided if name is not None)
    return {
        f"decided_by:{name}": ratio(counted[name], total)
        for name in sorted(set(known) | set(counted))
    }


def out_of_scope_metrics(decisions: Sequence[LabelDecision]) -> Metrics:
    hit = sum(d.out_of_scope_expected and d.out_of_scope_predicted for d in decisions)
    missed = sum(d.out_of_scope_expected and not d.out_of_scope_predicted for d in decisions)
    false_alarm = sum(not d.out_of_scope_expected and d.out_of_scope_predicted for d in decisions)
    return prf("oos_", hit, false_alarm, missed)


def label_counts(decisions: Sequence[LabelDecision], label: str) -> tuple[int, int, int]:
    true_positive = sum(label in d.predicted and label in d.expected for d in decisions)
    false_positive = sum(label in d.predicted and label not in d.expected for d in decisions)
    false_negative = sum(label in d.expected and label not in d.predicted for d in decisions)
    return true_positive, false_positive, false_negative


def single_label_metrics(decisions: Sequence[LabelDecision]) -> Metrics:
    items = len(decisions)
    in_scope = [d for d in decisions if not d.out_of_scope_expected]
    labels = sorted({name for d in decisions for name in d.expected | d.predicted})
    metrics: Metrics = {
        "items": items,
        "failed": sum(d.failed for d in decisions),
        "accuracy": ratio(sum(d.correct for d in decisions), items),
        "in_scope_accuracy": ratio(sum(d.correct for d in in_scope), len(in_scope)),
    }
    label_f1: list[float | None] = []
    for label in labels:
        counts = label_counts(decisions, label)
        label_f1.append(f1_of(*counts))
        metrics.update({f"{name}:{label}": value for name, value in prf("", *counts).items()})
    out_of_scope = out_of_scope_metrics(decisions)
    involves_out_of_scope = any(
        d.out_of_scope_expected or d.out_of_scope_predicted for d in decisions
    )
    metrics["in_scope_macro_f1"] = mean_of(label_f1)
    metrics["macro_f1"] = mean_of(
        label_f1 + [out_of_scope["oos_f1"]] if involves_out_of_scope else label_f1
    )
    metrics.update(out_of_scope)
    metrics.update(decided_by_rates((d.decided_by for d in decisions), items, CLASSIFY_DECIDERS))
    return metrics


def classify_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    return single_label_metrics(
        [
            single_decision(
                label_or_none(o.case.case_id, o.case.expected), o.output, not o.succeeded
            )
            for o in outcomes
        ]
    )


def classify_batch_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    decisions = [decision for o in outcomes for decision in batch_decisions(o)]
    return {
        "batches": len(outcomes),
        "failed_batches": sum(not o.succeeded for o in outcomes),
        **single_label_metrics(decisions),
    }


def classify_multiple_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    decisions = [
        multiple_decision(label_list(o.case.case_id, o.case.expected), o.output, not o.succeeded)
        for o in outcomes
    ]
    items = len(decisions)
    true_positive = sum(len(d.expected & d.predicted) for d in decisions)
    false_positive = sum(len(d.predicted - d.expected) for d in decisions)
    false_negative = sum(len(d.expected - d.predicted) for d in decisions)
    return {
        "items": items,
        "failed": sum(d.failed for d in decisions),
        "exact_match": ratio(sum(d.correct for d in decisions), items),
        **prf("micro_", true_positive, false_positive, false_negative),
        **out_of_scope_metrics(decisions),
        **decided_by_rates((d.decided_by for d in decisions), items, CLASSIFY_DECIDERS),
    }


def linked_of(output: Any) -> tuple[str | None, list[str]] | None:
    if not isinstance(output, dict):
        return None
    code = output.get("code")
    candidates = output.get("candidates")
    if not (code is None or isinstance(code, str)) or not isinstance(candidates, list):
        return None
    codes = [
        record["code"]
        for record in candidates
        if isinstance(record, dict) and isinstance(record.get("code"), str)
    ]
    if len(codes) != len(candidates):
        return None
    return code, codes


def link_entity_metrics(outcomes: Sequence[BlockOutcome], *, k: int = 5) -> Metrics:
    if k < 1:
        raise ValueError("scoring/blocks/labels.py: k: must be at least 1")
    cases = len(outcomes)
    correct = linked_correct = no_link_correct = found_in_candidates = 0
    linked_cases = no_link_cases = 0
    for outcome in outcomes:
        expected = label_or_none(outcome.case.case_id, outcome.case.expected)
        parsed = linked_of(outcome.output) if outcome.succeeded else None
        hit = parsed is not None and parsed[0] == expected
        correct += hit
        if expected is None:
            no_link_cases += 1
            no_link_correct += hit
        else:
            linked_cases += 1
            linked_correct += hit
            found_in_candidates += parsed is not None and expected in parsed[1][:k]
    return {
        "cases": cases,
        "failed": sum(not o.succeeded for o in outcomes),
        "accuracy": ratio(correct, cases),
        "linked_accuracy": ratio(linked_correct, linked_cases),
        "no_link_accuracy": ratio(no_link_correct, no_link_cases),
        f"candidate_recall@{k}": ratio(found_in_candidates, linked_cases),
    }


def iso_date_or_none(case_id: str, value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            if date.fromisoformat(value).isoformat() == value:
                return value
        except ValueError:
            pass
    raise ValueError(
        f"scoring/blocks/labels.py: expected: case '{case_id}' must be a YYYY-MM-DD date or null"
    )


def resolved_of(output: Any) -> tuple[str | None, str] | None:
    if not isinstance(output, dict):
        return None
    value = output.get("value")
    decided_by = output.get("decided_by")
    if not (value is None or isinstance(value, str)) or not isinstance(decided_by, str):
        return None
    return value, decided_by


def resolve_date_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    cases = len(outcomes)
    correct = resolved_correct = unresolved_correct = resolved_cases = unresolved_cases = 0
    decided: list[str | None] = []
    for outcome in outcomes:
        expected = iso_date_or_none(outcome.case.case_id, outcome.case.expected)
        parsed = resolved_of(outcome.output) if outcome.succeeded else None
        decided.append(None if parsed is None else parsed[1])
        hit = parsed is not None and parsed[0] == expected
        correct += hit
        if expected is None:
            unresolved_cases += 1
            unresolved_correct += hit
        else:
            resolved_cases += 1
            resolved_correct += hit
    return {
        "cases": cases,
        "failed": sum(not o.succeeded for o in outcomes),
        "accuracy": ratio(correct, cases),
        "resolved_accuracy": ratio(resolved_correct, resolved_cases),
        "unresolved_accuracy": ratio(unresolved_correct, unresolved_cases),
        **decided_by_rates(decided, cases, RESOLVE_DATE_DECIDERS),
    }


def normalize_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    cases = len(outcomes)
    correct = 0
    for outcome in outcomes:
        expected = outcome.case.expected
        if not isinstance(expected, str):
            raise ValueError(
                f"scoring/blocks/labels.py: expected: case '{outcome.case.case_id}' "
                "must be a string"
            )
        correct += outcome.succeeded and outcome.output == expected
    return {
        "cases": cases,
        "failed": sum(not o.succeeded for o in outcomes),
        "exact_match": ratio(correct, cases),
    }

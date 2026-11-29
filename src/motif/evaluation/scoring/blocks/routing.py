from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.counts import Metrics, f1_of, mean_of

ROUTE_REASONS = ("rule", "label", "model", "no_label", "low_confidence", "unrouted_label")
FALLBACK_REASONS = frozenset({"no_label", "low_confidence", "unrouted_label"})


@dataclass(frozen=True)
class RouteDecision:
    expected: str
    predicted: str | None
    reason: str | None

    @property
    def failed(self) -> bool:
        return self.predicted is None

    @property
    def correct(self) -> bool:
        return self.predicted == self.expected

    @property
    def fell_back(self) -> bool:
        return self.reason in FALLBACK_REASONS


def expected_destination(outcome: BlockOutcome) -> str:
    expected = outcome.case.expected
    if not isinstance(expected, str) or not expected:
        raise ValueError(
            f"scoring/blocks/routing.py: expected: case '{outcome.case.case_id}' "
            "must be a non-empty destination string"
        )
    return expected


def decision_of(outcome: BlockOutcome) -> RouteDecision:
    expected = expected_destination(outcome)
    output: Any = outcome.output
    if not outcome.succeeded or not isinstance(output, dict):
        return RouteDecision(expected, None, None)
    destination = output.get("destination")
    reason = output.get("reason")
    if not isinstance(destination, str) or not destination or not isinstance(reason, str):
        return RouteDecision(expected, None, None)
    return RouteDecision(expected, destination, reason)


def destination_scores(decisions: Sequence[RouteDecision]) -> dict[str, float | None]:
    destinations = sorted(
        {d.expected for d in decisions} | {d.predicted for d in decisions if d.predicted}
    )
    scores: dict[str, float | None] = {}
    for name in destinations:
        true_positive = sum(1 for d in decisions if d.expected == name and d.predicted == name)
        false_positive = sum(1 for d in decisions if d.predicted == name and d.expected != name)
        false_negative = sum(1 for d in decisions if d.expected == name and d.predicted != name)
        scores[f"precision:{name}"] = ratio(true_positive, true_positive + false_positive)
        scores[f"recall:{name}"] = ratio(true_positive, true_positive + false_negative)
        scores[f"f1:{name}"] = f1_of(true_positive, false_positive, false_negative)
    return scores


def routing_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    decisions = [decision_of(outcome) for outcome in outcomes]
    total = len(decisions)
    scores = destination_scores(decisions)
    by_model = [d for d in decisions if d.reason == "model"]
    metrics: Metrics = {
        "cases": total,
        "failed": sum(1 for d in decisions if d.failed),
        "accuracy": ratio(sum(1 for d in decisions if d.correct), total),
        "macro_f1": mean_of([v for k, v in scores.items() if k.startswith("f1:")]),
        "fallback_rate": ratio(sum(1 for d in decisions if d.fell_back), total),
        "model_resolved_accuracy": ratio(sum(1 for d in by_model if d.correct), len(by_model)),
    }
    for reason in ROUTE_REASONS:
        metrics[f"reason:{reason}"] = ratio(sum(1 for d in decisions if d.reason == reason), total)
    return {**metrics, **scores}

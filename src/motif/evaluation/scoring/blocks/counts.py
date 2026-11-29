from collections.abc import Sequence

from motif.evaluation.analysis.block_runner import ratio

Metrics = dict[str, float | int | None]


def precision_of(true_positive: int, false_positive: int) -> float | None:
    return ratio(true_positive, true_positive + false_positive)


def recall_of(true_positive: int, false_negative: int) -> float | None:
    return ratio(true_positive, true_positive + false_negative)


def f1_of(true_positive: int, false_positive: int, false_negative: int) -> float | None:
    return ratio(2 * true_positive, 2 * true_positive + false_positive + false_negative)


def mean_of(values: Sequence[float | None]) -> float | None:
    defined = [value for value in values if value is not None]
    return ratio(sum(defined), len(defined))


def prf(prefix: str, true_positive: int, false_positive: int, false_negative: int) -> Metrics:
    return {
        f"{prefix}precision": precision_of(true_positive, false_positive),
        f"{prefix}recall": recall_of(true_positive, false_negative),
        f"{prefix}f1": f1_of(true_positive, false_positive, false_negative),
    }

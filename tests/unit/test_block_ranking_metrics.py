import math
from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.ranking import ranking_metrics


def documents(*identifiers: str) -> list[dict[str, Any]]:
    return [{"id": identifier, "text": identifier, "score": None} for identifier in identifiers]


def outcome(expected: Any, output: Any = None, error: str | None = None) -> BlockOutcome:
    return BlockOutcome(case=BlockCase(case_id="c", expected=expected), output=output, error=error)


def test_a_perfect_ranking_scores_one_everywhere() -> None:
    metrics = ranking_metrics([outcome(["a", "b"], documents("a", "b", "x"))], k=2)
    assert metrics == {
        "cases": 1,
        "errors": 0,
        "recall_at_k": 1.0,
        "precision_at_k": 1.0,
        "mrr": 1.0,
        "ndcg_at_k": 1.0,
        "hit_rate": 1.0,
    }


def test_metrics_are_means_over_cases_and_the_cutoff_matters() -> None:
    metrics = ranking_metrics(
        [
            outcome(["a"], documents("x", "a")),
            outcome(["b"], documents("x", "y", "b")),
        ],
        k=2,
    )
    assert metrics["recall_at_k"] == 0.5
    assert metrics["precision_at_k"] == 0.25
    assert metrics["mrr"] == pytest.approx((1 / 2 + 1 / 3) / 2)
    assert metrics["ndcg_at_k"] == pytest.approx((1 / math.log2(3)) / 2)
    assert metrics["hit_rate"] == 0.5


def test_an_error_counts_as_an_empty_ranking_not_a_skipped_case() -> None:
    metrics = ranking_metrics(
        [outcome(["a"], documents("a")), outcome(["a"], documents("a"), error="Boom")], k=1
    )
    assert metrics["errors"] == 1
    assert metrics["recall_at_k"] == 0.5
    assert metrics["hit_rate"] == 0.5
    assert metrics["mrr"] == 0.5


def test_duplicate_documents_count_once_at_their_first_position() -> None:
    metrics = ranking_metrics([outcome(["a", "b"], documents("a", "a", "b"))], k=2)
    assert metrics["recall_at_k"] == 1.0


def test_malformed_output_is_an_empty_ranking() -> None:
    metrics = ranking_metrics([outcome(["a"], "a"), outcome(["a"], [{"text": "a"}])], k=1)
    assert metrics["hit_rate"] == 0.0


def test_no_cases_yield_none_not_zero() -> None:
    metrics = ranking_metrics([], k=3)
    assert metrics["cases"] == 0
    assert metrics["recall_at_k"] is None
    assert metrics["hit_rate"] is None


@pytest.mark.parametrize("expected", [[], None, "a", [""], [1]])
def test_a_case_without_relevant_ids_is_a_dataset_error(expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/ranking.py: expected"):
        ranking_metrics([outcome(expected, documents("a"))], k=1)


def test_k_must_be_positive() -> None:
    with pytest.raises(ValueError, match="scoring/blocks/ranking.py: k"):
        ranking_metrics([], k=0)

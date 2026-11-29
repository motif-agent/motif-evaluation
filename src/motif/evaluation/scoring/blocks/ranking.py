from collections.abc import Sequence

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.retrieval import (
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
)


def relevant_ids(outcome: BlockOutcome) -> set[str]:
    expected = outcome.case.expected
    if (
        not isinstance(expected, list)
        or not expected
        or not all(isinstance(identifier, str) and identifier for identifier in expected)
    ):
        raise ValueError(
            f"scoring/blocks/ranking.py: expected: case '{outcome.case.case_id}' "
            "must list at least one relevant document id"
        )
    return set(expected)


def returned_ids(outcome: BlockOutcome) -> list[str]:
    if outcome.error is not None or not isinstance(outcome.output, list):
        return []
    ranked: list[str] = []
    for document in outcome.output:
        identifier = document.get("id") if isinstance(document, dict) else None
        if isinstance(identifier, str) and identifier not in ranked:
            ranked.append(identifier)
    return ranked


def ranking_metrics(outcomes: Sequence[BlockOutcome], k: int) -> dict[str, float | int | None]:
    if k < 1:
        raise ValueError("scoring/blocks/ranking.py: k: must be at least 1")
    recall = precision = mrr = ndcg = hits = 0.0
    for outcome in outcomes:
        relevant, ranked = relevant_ids(outcome), returned_ids(outcome)
        recall += recall_at_k(ranked, relevant, k)
        precision += precision_at_k(ranked, relevant, k)
        mrr += reciprocal_rank(ranked, relevant)
        ndcg += ndcg_at_k(ranked, relevant, k)
        hits += bool(set(ranked[:k]) & relevant)
    cases = len(outcomes)
    return {
        "cases": cases,
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "recall_at_k": ratio(recall, cases),
        "precision_at_k": ratio(precision, cases),
        "mrr": ratio(mrr, cases),
        "ndcg_at_k": ratio(ndcg, cases),
        "hit_rate": ratio(hits, cases),
    }

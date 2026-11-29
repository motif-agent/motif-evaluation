import math

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.verdict import Verdict


def ranked_docs(result: ExecutionResult | None) -> list[str]:
    if result is None:
        return []
    seen: list[str] = []
    for evidence in result.evidence:
        if evidence.doc_id and evidence.doc_id not in seen:
            seen.append(evidence.doc_id)
    return seen


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    return len(set(ranked[:k]) & relevant) / len(relevant) if relevant else 0.0


def precision_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    top = ranked[:k]
    return len([d for d in top if d in relevant]) / len(top) if top else 0.0


def reciprocal_rank(ranked: list[str], relevant: set[str]) -> float:
    for position, doc in enumerate(ranked, start=1):
        if doc in relevant:
            return 1.0 / position
    return 0.0


def ndcg_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    dcg = sum(1.0 / math.log2(i + 2) for i, doc in enumerate(ranked[:k]) if doc in relevant)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(relevant), k)))
    return dcg / ideal if ideal else 0.0


def rank_metrics(case: EvaluationCase, result: ExecutionResult | None) -> dict[str, float]:
    ranked, relevant, k = ranked_docs(result), set(case.relevant_docs or []), case.k
    return {
        "recall": recall_at_k(ranked, relevant, k),
        "precision": precision_at_k(ranked, relevant, k),
        "mrr": reciprocal_rank(ranked, relevant),
        "ndcg": ndcg_at_k(ranked, relevant, k),
    }


def score_retrieval(case: EvaluationCase, result: ExecutionResult) -> Verdict:
    metrics = rank_metrics(case, result)
    threshold = 1.0 if case.threshold is None else case.threshold
    if metrics["recall"] + 1e-12 >= threshold:
        return Verdict(
            passed=True, deterministic=True, reason_code="RETRIEVED", details=dict(metrics)
        )
    return Verdict(
        passed=False, deterministic=True, reason_code="RETRIEVAL_MISS", details=dict(metrics)
    )

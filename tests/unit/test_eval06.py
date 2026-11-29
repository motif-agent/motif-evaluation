import math
from typing import Any

import pytest
from pydantic import ValidationError

from motif.evaluation.analysis.ab import ABRefused, ab_markdown, ab_report
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import EvidenceView, ExecutionResult
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import GatePolicy
from motif.evaluation.scoring.registry import ScorerRegistry
from motif.evaluation.scoring.retrieval import (
    ndcg_at_k,
    precision_at_k,
    ranked_docs,
    recall_at_k,
    reciprocal_rank,
    score_retrieval,
)


def case(case_id: str, relevant: list[str], k: int = 3, **over: Any) -> EvaluationCase:
    return EvaluationCase(
        case_id=case_id,
        question=f"q-{case_id}",
        type="retrieval",
        relevant_docs=relevant,
        k=k,
        **over,
    )


def result(*docs: str) -> ExecutionResult:
    return ExecutionResult(
        outcome="answered",
        evidence=tuple(EvidenceView(id=f"E{i}", doc_id=d) for i, d in enumerate(docs, 1)),
    )


def test_rank_metrics_on_known_rankings() -> None:
    ranked, relevant = ["a", "b", "c", "d"], {"b", "d"}
    assert recall_at_k(ranked, relevant, 2) == 0.5 and recall_at_k(ranked, relevant, 4) == 1.0
    assert precision_at_k(ranked, relevant, 4) == 0.5 and precision_at_k([], relevant, 3) == 0.0
    assert reciprocal_rank(ranked, relevant) == 0.5 and reciprocal_rank(["x"], relevant) == 0.0
    ideal = 1 + 1 / math.log2(3)
    assert ndcg_at_k(["b", "d", "a"], relevant, 3) == pytest.approx(1.0)
    assert ndcg_at_k(ranked, relevant, 4) == pytest.approx(
        (1 / math.log2(3) + 1 / math.log2(5)) / ideal
    )
    assert ndcg_at_k(["a"], set(), 3) == 0.0 and recall_at_k(ranked, set(), 3) == 0.0


def test_ranking_uses_unique_doc_ids_in_evidence_order() -> None:
    mixed = ExecutionResult(
        outcome="answered",
        evidence=(
            EvidenceView(id="E1", doc_id="a"),
            EvidenceView(id="E2", kind="tool"),
            EvidenceView(id="E3", doc_id="a"),
            EvidenceView(id="E4", doc_id="b"),
        ),
    )
    assert ranked_docs(mixed) == ["a", "b"] and ranked_docs(None) == []


def test_a_retrieval_case_needs_relevant_docs_and_passes_on_recall() -> None:
    with pytest.raises(ValidationError):
        EvaluationCase(case_id="x", question="q", type="retrieval")
    c = case("r1", ["b", "d"], k=3)
    assert not score_retrieval(c, result("a", "b", "c", "d")).passed
    assert score_retrieval(c, result("d", "b", "c")).passed
    relaxed = case("r2", ["b", "d"], k=3, threshold=0.5)
    assert score_retrieval(relaxed, result("a", "b", "c")).passed
    verdict = score_retrieval(c, result("x"))
    assert verdict.reason_code == "RETRIEVAL_MISS" and verdict.details["recall"] == 0.0


class Ranker:
    def __init__(self, ranking: dict[str, list[str]]) -> None:
        self.ranking = ranking

    async def execute(self, c: EvaluationCase) -> ExecutionResult:
        return result(*self.ranking[c.case_id])


CASES = [case("r1", ["a"]), case("r2", ["b", "c"]), case("r3", ["d"])]
VECTOR = {"r1": ["a", "x", "y"], "r2": ["x", "b", "y"], "r3": ["x", "y", "z"]}
HYBRID = {
    "r1": ["a", "x", "y"],
    "r2": ["b", "c", "x"],
    "r3": ["d", "x", "y"],
}
RERANK = {"r1": ["a", "x", "y"], "r2": ["b", "c", "x"], "r3": ["x", "d", "y"]}


async def run(ranking: dict[str, list[str]], version: str = "ds1"):  # type: ignore[no-untyped-def]
    return await run_cases(
        CASES,
        Ranker(ranking),
        target_ref=TargetRef(agent_id="hr"),
        dataset_version=version,
        scorer=ScorerRegistry().score,
    )


async def test_summary_reports_mean_retrieval_metrics_and_none_without_cases() -> None:
    metrics = summarize(await run(HYBRID))
    assert metrics["retrieval_case_count"] == 3 and metrics["retrieval_recall_at_k"] == 1.0
    assert metrics["retrieval_mrr"] == 1.0
    empty = await run_cases([], Ranker({}), target_ref=TargetRef(agent_id="a"), dataset_version="e")
    m = summarize(empty)
    assert m["retrieval_recall_at_k"] is None and m["retrieval_case_count"] == 0


async def test_ab_report_compares_modes_against_the_first_label() -> None:
    runs = {"vector": await run(VECTOR), "hybrid": await run(HYBRID), "rerank": await run(RERANK)}
    report = ab_report(runs)
    row = {r["metric"]: r for r in report["rows"]}
    recall = row["retrieval_recall_at_k"]
    assert recall["values"]["vector"] < recall["values"]["hybrid"] == 1.0
    assert recall["delta_vs_vector"]["hybrid"] > 0
    mrr = row["retrieval_mrr"]["values"]
    assert mrr["hybrid"] > mrr["rerank"] > mrr["vector"]
    text = ab_markdown(report)
    assert "vector" in text and "retrieval_ndcg_at_k" in text and "ds1" in text


async def test_ab_refuses_different_datasets_or_a_single_run() -> None:
    with pytest.raises(ABRefused, match="differ"):
        ab_report({"a": await run(VECTOR), "b": await run(HYBRID, version="ds2")})
    with pytest.raises(ABRefused, match="two"):
        ab_report({"a": await run(VECTOR)})


async def test_a_worse_mode_fails_the_gate_against_the_baseline() -> None:
    good, worse = await run(HYBRID), await run(VECTOR)
    policy = GatePolicy(regression_tolerance={"retrieval_recall_at_k": 0.05, "retrieval_mrr": 0.05})
    blocked = evaluate_gate(worse, summarize(worse), policy, summarize(good))
    assert {v.metric for v in blocked.violations if v.code == "REGRESSION"} == {
        "retrieval_recall_at_k",
        "retrieval_mrr",
    }
    assert evaluate_gate(good, summarize(good), policy, summarize(worse)).passed
    loose = GatePolicy(regression_tolerance={"retrieval_recall_at_k": 0.9, "retrieval_mrr": 0.9})
    assert evaluate_gate(worse, summarize(worse), loose, summarize(good)).passed

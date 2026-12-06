from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from block_support import scripted_model, target_for
from motif.agent.blocks.generate import generate
from motif.agent.blocks.merge_ranked import merge_ranked
from motif.agent.blocks.repository.search import Document, SearchProvider, SearchRequest
from motif.agent.blocks.retrieve import retrieve
from motif.agent.blocks.structured_output import structured_output

from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.ranking import ranking_metrics
from motif.evaluation.scoring.blocks.structured import structured_output_metrics
from motif.evaluation.scoring.blocks.text import text_metrics


def scripted_search(results: Mapping[str, list[dict[str, Any]]]) -> SearchProvider:
    async def search(request: SearchRequest) -> Mapping[str, Any]:
        return {"documents": results[request.query]}

    return SearchProvider("search", search)


async def test_retrieve_is_scored_on_what_the_block_returns_after_minimum_score() -> None:
    source = scripted_search(
        {
            "환불": [
                {"id": "refund", "text": "환불 규정", "score": 0.4},
                {"id": "faq", "text": "자주 묻는 질문", "score": 0.9},
            ],
            "배송": [{"id": "delivery", "text": "배송 안내", "score": 0.8}],
        }
    )
    target = target_for(retrieve, [source], {"source": source, "minimum_score": 0.5})
    cases = [
        BlockCase(case_id="refund", arguments={"query": "환불"}, expected=["refund"]),
        BlockCase(case_id="delivery", arguments={"query": "배송"}, expected=["delivery"]),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert [d["id"] for d in outcomes[0].output] == ["faq"]
    metrics = ranking_metrics(outcomes, k=3)
    assert metrics["recall_at_k"] == 0.5
    assert metrics["hit_rate"] == 0.5
    assert metrics["mrr"] == 0.5
    assert metrics["precision_at_k"] == 0.5


async def test_retrieve_errors_lower_the_metric_instead_of_vanishing() -> None:
    source = scripted_search({"환불": [{"id": "refund", "text": "환불", "score": 1.0}]})
    target = target_for(retrieve, [source], {"source": source})
    cases = [
        BlockCase(case_id="ok", arguments={"query": "환불"}, expected=["refund"]),
        BlockCase(case_id="blank", arguments={"query": " "}, expected=["refund"]),
    ]
    metrics = ranking_metrics(await run_block_cases(cases, target.execute), k=1)
    assert (metrics["errors"], metrics["recall_at_k"]) == (1, 0.5)


async def test_merge_ranked_limit_cuts_a_relevant_document() -> None:
    first = [Document("a", "a"), Document("b", "b")]
    second = [Document("b", "b"), Document("c", "c")]
    target = target_for(merge_ranked, fixed={"limit": 1})
    cases = [BlockCase(case_id="m", arguments={"rankings": [first, second]}, expected=["b", "a"])]
    (outcome,) = await run_block_cases(cases, target.execute)
    assert [d["id"] for d in outcome.output] == ["b"]
    metrics = ranking_metrics([outcome], k=2)
    assert (metrics["recall_at_k"], metrics["precision_at_k"], metrics["mrr"]) == (0.5, 1.0, 1.0)


@dataclass(frozen=True)
class LeaveRequest:
    employee: str
    days: int


def leave_request(response: Mapping[str, Any]) -> LeaveRequest:
    return LeaveRequest(str(response["employee"]), int(response["days"]))


async def test_structured_output_parse_failures_and_wrong_fields_are_counted() -> None:
    model = scripted_model(
        {
            "김 2일": {"employee": "김", "days": 2},
            "이 3일": {"employee": "이", "days": 4},
            "알 수 없음": {"employee": "박"},
        }
    )
    target = target_for(structured_output, [model], {"model": model, "parse": leave_request})
    expectations = {
        "김 2일": {"employee": "김", "days": 2},
        "이 3일": {"employee": "이", "days": 3},
        "알 수 없음": {"employee": "박", "days": 1},
    }
    cases = [
        BlockCase(case_id=text, arguments={"input": text}, expected=expected)
        for text, expected in expectations.items()
    ]
    metrics = structured_output_metrics(await run_block_cases(cases, target.execute))
    assert metrics["parse_success_rate"] == pytest.approx(2 / 3)
    assert metrics["field_accuracy"] == 0.5
    assert metrics["exact_match_rate"] == pytest.approx(1 / 3)


async def test_generate_text_checks() -> None:
    model = scripted_model(
        {
            "환불": {"text": "환불은 3일 안에 처리됩니다"},
            "배송": {"text": "배송은 무조건 내일 도착을 보장합니다"},
        }
    )
    writer = target_for(generate, [model], {"model": model, "prompt": "답하라"})
    expected = {"required": ["3일"], "forbidden": ["보장", "무조건"]}
    generated = await run_block_cases(
        [
            BlockCase(case_id="refund", arguments={"input": "환불"}, expected=expected),
            BlockCase(case_id="delivery", arguments={"input": "배송"}, expected=expected),
        ],
        writer.execute,
    )
    metrics = text_metrics(generated)
    assert (metrics["required_coverage"], metrics["forbidden_violations"]) == (0.5, 2)
    assert metrics["clean_rate"] == 0.5

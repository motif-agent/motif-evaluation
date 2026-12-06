from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from block_support import scripted_model, target_for
from motif.agent.blocks.calculate import calculate
from motif.agent.blocks.clarify import clarify
from motif.agent.blocks.clarify.service import Slot
from motif.agent.blocks.dispatch_tool import dispatch_tool
from motif.agent.blocks.generate import generate
from motif.agent.blocks.merge_ranked import merge_ranked
from motif.agent.blocks.render_template import render_template
from motif.agent.blocks.repository.search import Document, SearchProvider, SearchRequest
from motif.agent.blocks.retrieve import retrieve
from motif.agent.blocks.structured_output import structured_output
from motif.agent.blocks.track_state import track_state
from motif.agent.blocks.track_state.service import DialogueState
from motif.agent.sdk import Registered, register

from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.dialogue import clarification_metrics, state_tracking_metrics
from motif.evaluation.scoring.blocks.numeric import calculation_accuracy
from motif.evaluation.scoring.blocks.ranking import ranking_metrics
from motif.evaluation.scoring.blocks.structured import structured_output_metrics
from motif.evaluation.scoring.blocks.text import text_metrics
from motif.evaluation.scoring.blocks.tools import tool_dispatch_metrics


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


async def test_calculate_is_exact_unless_a_tolerance_is_given() -> None:
    target = target_for(calculate)
    cases = [
        BlockCase(
            case_id="sum",
            arguments={"expression": "a + b", "variables": {"a": 1, "b": 2}},
            expected="3",
        ),
        BlockCase(case_id="third", arguments={"expression": "1 / 3"}, expected="0.3333"),
        BlockCase(case_id="bad", arguments={"expression": "import os"}, expected="0"),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert calculation_accuracy(outcomes)["accuracy"] == pytest.approx(1 / 3)
    tolerant = calculation_accuracy(outcomes, tolerance=Decimal("0.001"))
    assert tolerant["accuracy"] == pytest.approx(2 / 3)


async def test_render_template_and_generate_text_checks() -> None:
    template = target_for(render_template, fixed={"template": "${name}님, 환불이 접수되었습니다"})
    rendered = await run_block_cases(
        [
            BlockCase(
                case_id="kim",
                arguments={"values": {"name": "김"}},
                expected={"exact": "김님, 환불이 접수되었습니다"},
            ),
            BlockCase(
                case_id="missing",
                arguments={"values": {}},
                expected={"exact": "님, 환불이 접수되었습니다"},
            ),
        ],
        template.execute,
    )
    assert rendered[1].error == "TemplateInvalid"
    assert text_metrics(rendered)["exact_match_rate"] == 0.5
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


async def test_clarify_and_track_state_metrics_on_real_blocks() -> None:
    required = [Slot("date", "언제 쉬시나요?"), Slot("days", "며칠 쉬시나요?")]
    asker = target_for(clarify, fixed={"required": required})
    clarified = await run_block_cases(
        [
            BlockCase(case_id="none", arguments={"filled": {}}, expected=["date", "days"]),
            BlockCase(
                case_id="all", arguments={"filled": {"date": "내일", "days": 2}}, expected=[]
            ),
            BlockCase(case_id="label-wrong", arguments={"filled": {"date": "내일"}}, expected=[]),
        ],
        asker.execute,
    )
    metrics = clarification_metrics(clarified)
    assert metrics["missing_recall"] == 1.0
    assert metrics["missing_precision"] == pytest.approx(2 / 3)
    assert metrics["unnecessary_clarification_rate"] == 0.5
    tracker = target_for(track_state, fixed={"known": ["date", "days"]})
    start = DialogueState({"date": "내일"}, 1)
    tracked = await run_block_cases(
        [
            BlockCase(
                case_id="add",
                arguments={"state": start, "updates": {"days": 2}},
                expected={"slots": {"date": "내일", "days": 2}, "turn": 2},
            ),
            BlockCase(
                case_id="clear-expected",
                arguments={"state": start, "updates": {"days": 2}},
                expected={"slots": {"days": 2}, "turn": 2},
            ),
            BlockCase(
                case_id="unknown",
                arguments={"state": start, "updates": {"reason": "병가"}},
                expected={"slots": {"date": "내일"}, "turn": 2},
            ),
        ],
        tracker.execute,
    )
    state = state_tracking_metrics(tracked)
    assert state["errors"] == 1
    assert state["slot_accuracy"] == pytest.approx(3 / 5)
    assert state["exact_state_match_rate"] == pytest.approx(1 / 3)


@register("leave", "request")
async def request_leave(employee: str, days: int = 1) -> dict[str, Any]:
    return {"employee": employee, "days": days, "status": "접수" if days < 5 else "반려"}


async def test_dispatch_tool_success_and_result_match() -> None:
    tools: dict[str, Registered[..., Any]] = {"휴가신청": request_leave}
    target = target_for(dispatch_tool, fixed={"tools": tools}, tools=[request_leave])
    accepted = {"result": {"employee": "E1", "days": 2, "status": "접수"}}
    cases = [
        BlockCase(
            case_id="ok",
            arguments={
                "name": "휴가신청",
                "effect_id": "e1",
                "arguments": {"employee": "E1", "days": 2},
            },
            expected=accepted,
        ),
        BlockCase(
            case_id="rejected",
            arguments={
                "name": "휴가신청",
                "effect_id": "e2",
                "arguments": {"employee": "E1", "days": 9},
            },
            expected={"result": {"employee": "E1", "days": 9, "status": "접수"}},
        ),
        BlockCase(
            case_id="unknown-tool",
            arguments={"name": "퇴사", "effect_id": "e3", "arguments": {}},
            expected=accepted,
        ),
    ]
    metrics = tool_dispatch_metrics(await run_block_cases(cases, target.execute))
    assert metrics["success_rate"] == pytest.approx(2 / 3)
    assert metrics["result_match_rate"] == pytest.approx(1 / 3)

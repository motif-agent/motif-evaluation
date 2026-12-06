import base64
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from block_support import target_for
from motif.agent.blocks.answer import answer
from motif.agent.blocks.parse_document import parse_document
from motif.agent.blocks.parse_document.provider import ParseRequest, ParserProvider
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.rerank import rerank
from motif.agent.blocks.rerank.provider import RerankProvider, RerankRequest

from motif.evaluation.adapters.agent_base_runtime import (
    as_base64_bytes,
    as_documents,
    converted_arguments,
    file_bytes_under,
)
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.answer import answer_metrics
from motif.evaluation.scoring.blocks.documents import parse_document_metrics
from motif.evaluation.scoring.blocks.ranking import ranking_metrics

REFUND = {"id": "refund", "text": "환불은 결제 후 7일 이내에 신청할 수 있습니다."}
DELIVERY = {"id": "delivery", "text": "배송은 영업일 기준 2~3일이 걸립니다."}
FEES = {"id": "fees", "text": "단순 변심 반품은 왕복 배송비를 고객이 부담합니다."}
DOCUMENTS = [REFUND, DELIVERY, FEES]

ANSWERS: dict[str, Mapping[str, Any]] = {
    "환불 기한은?": {
        "text": "결제 후 7일 이내에 환불을 신청할 수 있습니다.",
        "claims": [
            {
                "text": "환불은 7일 이내 신청",
                "citations": [{"evidence_id": "refund", "quote": "결제 후 7일 이내에 신청"}],
            }
        ],
    },
    "반품 배송비는 누가 내나요?": {
        "text": "배송은 2~3일 걸립니다.",
        "claims": [
            {
                "text": "배송 기간",
                "citations": [{"evidence_id": "delivery", "quote": "영업일 기준 2~3일"}],
            }
        ],
    },
    "회원 등급 혜택은?": {"text": None, "claims": []},
    "포인트 적립률은?": {
        "text": "포인트는 1% 적립됩니다.",
        "claims": [
            {
                "text": "환불 규정",
                "citations": [{"evidence_id": "refund", "quote": "환불은 결제 후 7일 이내"}],
            }
        ],
    },
}


async def scripted_answer(request: ModelRequest) -> Mapping[str, Any]:
    return ANSWERS[request.input["question"]]


async def test_answer_decisions_citations_and_text_are_scored_on_the_real_block() -> None:
    model = ModelProvider("answer-llm", scripted_answer)
    target = target_for(
        answer,
        [model],
        {"model": model},
        arguments=converted_arguments({"documents": as_documents}),
    )
    cases = [
        BlockCase(
            case_id="refund",
            arguments={"question": "환불 기한은?", "documents": DOCUMENTS},
            expected={"abstain": False, "evidence": ["refund"], "required": ["7일"]},
        ),
        BlockCase(
            case_id="fees",
            arguments={"question": "반품 배송비는 누가 내나요?", "documents": DOCUMENTS},
            expected={"abstain": False, "evidence": ["fees"], "required": ["고객"]},
        ),
        BlockCase(
            case_id="grade",
            arguments={"question": "회원 등급 혜택은?", "documents": DOCUMENTS},
            expected={"abstain": True},
        ),
        BlockCase(
            case_id="points",
            arguments={"question": "포인트 적립률은?", "documents": DOCUMENTS},
            expected={"abstain": True, "forbidden": ["1%"]},
        ),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert [o.error for o in outcomes] == [None] * 4
    metrics = answer_metrics(outcomes)
    assert metrics["decision_accuracy"] == pytest.approx(3 / 4)
    assert (metrics["false_abstain_rate"], metrics["false_answer_rate"]) == (0.0, 0.5)
    assert (metrics["citation_precision"], metrics["citation_recall"]) == (0.5, 0.5)
    assert metrics["required_coverage"] == 0.5
    assert (metrics["forbidden_violations"], metrics["clean_rate"]) == (1, 0.0)


async def test_answer_quoting_text_that_is_not_in_the_documents_is_an_error() -> None:
    async def misquoting(request: ModelRequest) -> Mapping[str, Any]:
        return {
            "text": "환불은 30일 이내입니다.",
            "claims": [
                {
                    "text": "30일",
                    "citations": [{"evidence_id": "refund", "quote": "30일 이내에 신청할 수"}],
                }
            ],
        }

    model = ModelProvider("answer-llm", misquoting)
    target = target_for(
        answer,
        [model],
        {"model": model},
        arguments=converted_arguments({"documents": as_documents}),
    )
    case = BlockCase(
        case_id="misquote",
        arguments={"question": "환불 기한은?", "documents": DOCUMENTS},
        expected={"abstain": False, "evidence": ["refund"]},
    )
    (outcome,) = await run_block_cases([case], target.execute)
    assert outcome.error is not None
    metrics = answer_metrics([outcome])
    assert (metrics["errors"], metrics["false_abstain_rate"], metrics["citation_recall"]) == (
        1,
        1.0,
        0.0,
    )


async def test_rerank_is_scored_with_the_ranking_metrics() -> None:
    async def rank(request: RerankRequest) -> Mapping[str, Any]:
        scores = {"refund": 0.2, "delivery": 0.9, "fees": 0.5}
        return {"scores": {d.id: scores[d.id] for d in request.documents}}

    ranker = RerankProvider("reranker", rank)
    target = target_for(
        rerank,
        [ranker],
        {"provider": ranker, "limit": 2},
        arguments=converted_arguments({"documents": as_documents}),
    )
    cases = [
        BlockCase(
            case_id="delivery",
            arguments={"query": "배송 기간", "documents": DOCUMENTS},
            expected=["delivery"],
        ),
        BlockCase(
            case_id="refund",
            arguments={"query": "환불 기한", "documents": DOCUMENTS},
            expected=["refund"],
        ),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert [d["id"] for d in outcomes[0].output] == ["delivery", "fees"]
    metrics = ranking_metrics(outcomes, k=2)
    assert (metrics["hit_rate"], metrics["mrr"], metrics["recall_at_k"]) == (0.5, 0.5, 0.5)


PAGES = {
    b"%PDF-invoice": [(1, "청구서 번호 A-17"), (2, "합계 12,000원")],
    b"%PDF-receipt": [(1, "영수증 번호 R-9")],
}


async def parse(request: ParseRequest) -> Mapping[str, Any]:
    return {"pages": [{"number": n, "text": t} for n, t in PAGES[request.source]]}


async def test_parse_document_text_is_scored_by_character_error_rate(tmp_path: Path) -> None:
    (tmp_path / "invoice.pdf").write_bytes(b"%PDF-invoice")
    parser = ParserProvider("parser", parse)
    from_files = target_for(
        parse_document,
        [parser],
        {"provider": parser},
        arguments=converted_arguments({"source": file_bytes_under(tmp_path)}),
    )
    from_base64 = target_for(
        parse_document,
        [parser],
        {"provider": parser},
        arguments=converted_arguments({"source": as_base64_bytes}),
    )
    invoice = BlockCase(
        case_id="invoice",
        arguments={"source": "invoice.pdf"},
        expected={"pages": ["청구서 번호 A-17", "합계 12,000원"]},
    )
    receipt = BlockCase(
        case_id="receipt",
        arguments={"source": base64.b64encode(b"%PDF-receipt").decode()},
        expected={"pages": ["영수증 번호 R-8"]},
    )
    outside = BlockCase(
        case_id="outside",
        arguments={"source": "../secret.pdf"},
        expected={"pages": ["무엇이든"]},
    )
    outcomes = [
        *await run_block_cases([invoice, outside], from_files.execute),
        *await run_block_cases([receipt], from_base64.execute),
    ]
    assert [o.error for o in outcomes] == [None, "ValueError", None]
    metrics = parse_document_metrics(outcomes)
    assert metrics["character_error_rate"] == pytest.approx(5 / 35)
    assert metrics["exact_page_rate"] == pytest.approx(2 / 4)
    assert metrics["page_count_accuracy"] == pytest.approx(2 / 3)
    assert metrics["exact_document_rate"] == pytest.approx(1 / 3)

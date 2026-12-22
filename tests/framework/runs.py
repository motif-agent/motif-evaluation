from collections.abc import Mapping, Sequence
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.blocks.generate import generate
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.repository.search import SearchProvider, SearchRequest
from motif.agent.blocks.retrieve import retrieve
from motif.agent.sdk import (
    AssuranceRegistry,
    Context,
    OperationKind,
    PolicyLayer,
    ReleaseResult,
    Runtime,
    SecurityConfig,
    Snapshot,
    Verdict,
    VerificationCalls,
    VerificationResult,
    agent,
)

from motif.evaluation.adapters.runtime import AgentTarget, EvaluationCollector
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult

GROUNDED = "answer.grounded"
ANSWER_TEXT = "환불은 7일 이내에 가능합니다."
DELIVERY_TEXT = "배송은 2~3일 걸립니다."
RECEIPT_TEXT = "환불 시 영수증이 필요합니다."
CHECKED_BY_VERIFIER = "검증기만 본 문서입니다."
FAQ_DOCUMENTS = [
    {"id": "faq-2", "text": DELIVERY_TEXT, "score": 0.8},
    {"id": "faq-1", "text": ANSWER_TEXT, "score": 0.7},
]
SEARCH_ROUTE = "invoke:faq-index.search"


async def faq_index(request: SearchRequest) -> Mapping[str, Any]:
    if request.query == "verifier":
        return {"documents": [{"id": "audit-1", "text": CHECKED_BY_VERIFIER}]}
    return {"documents": FAQ_DOCUMENTS}


async def answer_model(request: ModelRequest) -> Mapping[str, Any]:
    return {"text": ANSWER_TEXT}


async def verifier_judge(content: bytes, operation: Any) -> bytes:
    return b'{"ok": true}'


FAQ = SearchProvider("faq-index", faq_index)
ANSWER = ModelProvider("answer-llm", answer_model)


class SearchingVerifier:
    verifier_version = "1"
    dimension_id = GROUNDED
    verifier_id = "searching"

    async def verify(
        self, calls: VerificationCalls, subject: Snapshot, evidence: Sequence[Snapshot]
    ) -> VerificationResult:
        await calls.invoke("judge-llm", "complete", {"subject": subject.digest})
        await calls.lookup(
            "faq-index", "search", {"query": "verifier", "limit": 1, "parameters": {}}
        )
        return VerificationResult(Verdict.PASS, ())


@agent
async def faq_agent(ctx: Context, question: str) -> ReleaseResult:
    found = await retrieve(ctx, question, source=FAQ, limit=3)
    text = await generate(
        ctx,
        model=ANSWER,
        prompt="근거로 답하라",
        input={"q": question, "docs": [d.id for d in found]},
    )
    return await ctx.release({"reply": {"answer": text}})


def faq_runtime(collector: EvaluationCollector) -> Runtime:
    registry = AssuranceRegistry()
    registry.register(GROUNDED, owner="app")
    adapters = {
        FAQ.route: FAQ.adapter,
        ANSWER.route: ANSWER.adapter,
        (OperationKind.MODEL_CALL, "judge-llm", "complete"): verifier_judge,
    }
    return Runtime.local(
        registry=registry,
        verifiers=[SearchingVerifier()],
        policy_layers=[PolicyLayer("org", required_dimensions=frozenset({GROUNDED}))],
        adapters=collector.recorded(adapters),
        security=SecurityConfig.development(),
        observers=[collector],
    )


def faq_case(**fields: Any) -> EvaluationCase:
    base: dict[str, Any] = {
        "case_id": "faq-refund",
        "question": "환불 되나요",
        "type": "runtime",
        "expected_status": "succeeded",
        "reference_contexts": [ANSWER_TEXT, RECEIPT_TEXT],
        "expected_tool_calls": [{"name": SEARCH_ROUTE}],
    }
    return EvaluationCase.model_validate({**base, **fields})


async def collected_faq_run(case: EvaluationCase | None = None) -> ExecutionResult:
    collector = EvaluationCollector()
    target = AgentTarget(faq_runtime(collector), faq_agent, collector)
    return await target.execute(case or faq_case())

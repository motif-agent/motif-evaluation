import json
from collections.abc import Sequence
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.sdk import (
    Context,
    ReleaseResult,
    Runtime,
    Snapshot,
    Verdict,
    VerificationResult,
    agent,
    verifier,
)

from motif.evaluation.adapters.agent_base_runtime import AgentTarget, EvaluationCollector
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import Status

SOURCES = {
    "환불 기간은?": "환불은 30일 이내에 가능합니다.",
    "전부 환불되나요?": "모든 판매는 최종입니다.",
}


async def draft_quote(request: dict[str, Any]) -> dict[str, Any]:
    return {"quote": "환불은 30일 이내에 가능합니다.", "usage": {"input_tokens": 12}}


@verifier("quote.in_source", verifier_id="exact-quote")
def exact_quote(candidate: Snapshot, evidence: Sequence[Snapshot]) -> VerificationResult:
    quote = json.loads(candidate.content)["quote"]
    found = any(quote in json.loads(source.content) for source in evidence)
    return VerificationResult(Verdict.PASS if found else Verdict.FAIL)


@agent
async def quoting_agent(ctx: Context, question: str) -> ReleaseResult:
    draft = await ctx.model("draft", {"question": question})
    return await ctx.release(draft, evidence=[SOURCES[question]])


def case(case_id: str, question: str) -> EvaluationCase:
    return EvaluationCase(
        case_id=case_id, question=question, type="runtime", expected_status="succeeded"
    )


async def test_a_development_runtime_is_evaluated_with_recorded_calls() -> None:
    collector = EvaluationCollector()
    runtime = Runtime.development(
        verifiers=[exact_quote],
        require=["quote.in_source"],
        agents=[quoting_agent],
        **collector.development_options(models={"draft": draft_quote}),
    )
    target = AgentTarget(runtime, quoting_agent, collector)
    try:
        released = await target.execute(case("ok", "환불 기간은?"))
        blocked = await target.execute(case("unsupported", "전부 환불되나요?"))
    finally:
        await runtime.aclose()

    assert released.status is Status.SUCCEEDED
    assert released.output == {
        "quote": "환불은 30일 이내에 가능합니다.",
        "usage": {"input_tokens": 12},
    }
    llm = [s for s in released.steps if s.type == "llm"]
    assert [s.name for s in llm] == ["model_call:draft.complete"]
    assert llm[0].prompt_tokens == 12
    assert [(s.name, s.status) for s in released.steps if s.type == "verification"] == [
        ("quote.in_source", "pass")
    ]
    assert blocked.status is not Status.SUCCEEDED
    assert [(s.name, s.status) for s in blocked.steps if s.type == "verification"] == [
        ("quote.in_source", "fail")
    ]

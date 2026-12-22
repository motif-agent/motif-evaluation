from collections.abc import Mapping, Sequence
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.blocks.classify import Label, classify
from motif.agent.blocks.generate import generate
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.repository.search import SearchProvider, SearchRequest
from motif.agent.blocks.retrieve import retrieve
from motif.agent.sdk import (
    AssuranceRegistry,
    Context,
    Diagnostic,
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
from motif.evaluation.analysis.release import release_control_metrics
from motif.evaluation.contracts.case import Budget, EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.run import CaseOutcome
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.scoring.efficiency import check_efficiency

GROUNDED = "answer.grounded"
ANSWER = "환불은 7일 이내에 가능합니다."
DOCUMENTS = [
    {"id": "faq-1", "text": ANSWER, "score": 0.91},
    {"id": "faq-2", "text": "배송은 2~3일 걸립니다.", "score": 0.30},
]
KEPT = {"id": "faq-1", "text": ANSWER, "score": 0.91, "metadata": {}}
LABELS = [Label("refund", "환불"), Label("delivery", "배송")]
CODES = ("unsupported_claim", "quote_mismatch")


def provider_with_usage(with_usage: bool) -> tuple[ModelProvider, ModelProvider]:
    async def intent(request: ModelRequest) -> Mapping[str, Any]:
        usage = {"usage": {"input_tokens": 10, "output_tokens": 2}} if with_usage else {}
        return {"label": "refund", **usage}

    async def answer(request: ModelRequest) -> Mapping[str, Any]:
        usage = {"usage": {"prompt_tokens": 30, "completion_tokens": 8}} if with_usage else {}
        return {"text": ANSWER, **usage}

    return ModelProvider("intent-llm", intent), ModelProvider("answer-llm", answer)


async def faq_index(request: SearchRequest) -> Mapping[str, Any]:
    return {"documents": DOCUMENTS}


FAQ = SearchProvider("faq-index", faq_index)


class Grounding:
    verifier_id = "grounding"
    verifier_version = "1"
    dimension_id = GROUNDED

    def __init__(self, verdict: Verdict) -> None:
        self.verdict = verdict

    async def verify(
        self, calls: VerificationCalls, subject: Snapshot, evidence: Sequence[Snapshot]
    ) -> VerificationResult:
        found = () if self.verdict is Verdict.PASS else tuple(Diagnostic(code) for code in CODES)
        return VerificationResult(self.verdict, found)


def build_agent(intent: ModelProvider, answer: ModelProvider) -> Any:
    @agent
    async def support_agent(ctx: Context, question: str) -> ReleaseResult:
        chosen = await classify(ctx, question, LABELS, model=intent, prompt="의도")
        found = await retrieve(ctx, question, source=FAQ, limit=3, minimum_score=0.5)
        text = await generate(
            ctx, model=answer, prompt="근거로 답하라", input={"docs": [d.id for d in found]}
        )
        return await ctx.release({"answer": text, "intent": chosen.choices[0].name})

    return support_agent


def runtime_case(**fields: Any) -> EvaluationCase:
    base: dict[str, Any] = {
        "case_id": "c1",
        "question": "환불 되나요",
        "type": "runtime",
        "expected_status": "succeeded",
    }
    return EvaluationCase.model_validate({**base, **fields})


async def run_agent(
    verdict: Verdict = Verdict.PASS,
    *,
    observed: bool = True,
    with_usage: bool = True,
    case: EvaluationCase | None = None,
) -> ExecutionResult:
    collector = EvaluationCollector()
    intent, answer = provider_with_usage(with_usage)
    registry = AssuranceRegistry()
    registry.register(GROUNDED, owner="app")
    runtime = Runtime.local(
        registry=registry,
        verifiers=[Grounding(verdict)],
        policy_layers=[PolicyLayer("org", required_dimensions=frozenset({GROUNDED}))],
        adapters=collector.recorded({p.route: p.adapter for p in (intent, answer, FAQ)}),
        security=SecurityConfig.development(),
        observers=[collector],
        result_observers=[collector] if observed else [],
    )
    return await AgentTarget(runtime, build_agent(intent, answer), collector).execute(
        case or runtime_case()
    )


def block_output(result: ExecutionResult, name: str) -> Any:
    (step,) = [s for s in result.steps if s.type == "block" and s.name.endswith("." + name)]
    return step.output


async def test_block_outputs_after_post_processing_are_observed_per_block() -> None:
    result = await run_agent()
    assert block_output(result, "retrieve") == [KEPT]
    assert block_output(result, "classify") == {
        "choices": [{"name": "refund", "confidence": None}],
        "decided_by": "model",
    }
    assert all(s.output_observed for s in result.steps if s.type == "block")


async def test_the_block_output_expectation_sees_what_the_provider_returned_but_the_block_dropped() -> (
    None
):
    result = await run_agent()
    kept_only = runtime_case(expected_block_outputs={"retrieve": [KEPT]})
    assert score_default(kept_only, result).passed
    provider_view = runtime_case(expected_block_outputs={"retrieve": DOCUMENTS})
    verdict = score_default(provider_view, result)
    assert verdict.reason_code == "BLOCK_OUTPUT"
    assert verdict.details["findings"] == ["BLOCK_OUTPUT_MISMATCH: retrieve"]


async def test_a_block_that_was_not_called_and_a_missing_observation_are_failures() -> None:
    result = await run_agent()
    missing = runtime_case(expected_block_outputs={"calculate": "3"})
    assert score_default(missing, result).details["findings"] == ["BLOCK_NOT_CALLED: calculate"]
    unobserved = await run_agent(observed=False)
    verdict = score_default(runtime_case(expected_block_outputs={"retrieve": [KEPT]}), unobserved)
    assert verdict.details["findings"] == ["BLOCK_OUTPUT_UNOBSERVED: retrieve"]
    assert unobserved.release is None


async def test_a_blocked_release_exposes_the_candidate_and_the_diagnostic_codes() -> None:
    result = await run_agent(Verdict.FAIL)
    assert result.output is None and result.outcome == "block"
    assert result.release is not None
    assert result.release.candidate == {"answer": ANSWER, "intent": "refund"}
    assert (result.release.decision, result.release.diagnostic_codes) == ("block", CODES)
    (verification,) = [s for s in result.steps if s.type == "verification"]
    assert (verification.status, verification.diagnostic_codes) == ("fail", CODES)


async def test_tokens_come_from_the_usage_key_of_the_recorded_model_responses() -> None:
    result = await run_agent()
    llm = [(s.prompt_tokens, s.completion_tokens) for s in result.steps if s.type == "llm"]
    assert llm == [(10, 2), (30, 8)]
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == (40, 10)
    assert result.usage.total_tokens == 50
    over = runtime_case(budget=Budget(max_tokens=49))
    assert [f.code for f in check_efficiency(over, result)] == ["BUDGET_EXCEEDED"]
    assert check_efficiency(runtime_case(budget=Budget(max_tokens=50)), result) == []


async def test_a_token_budget_without_usage_is_unobserved_not_a_pass() -> None:
    result = await run_agent(with_usage=False)
    assert result.usage.total_tokens == 0
    budget = runtime_case(budget=Budget(max_tokens=1000))
    assert [f.code for f in check_efficiency(budget, result)] == ["BUDGET_UNOBSERVED"]


async def test_false_block_false_allow_and_the_withheld_reasons_are_aggregated() -> None:
    plans = [
        ("allowed", Verdict.PASS, "release"),
        ("false-block", Verdict.FAIL, "release"),
        ("caught", Verdict.FAIL, "block"),
        ("false-allow", Verdict.PASS, "block"),
    ]
    outcomes = []
    for case_id, verdict, expected in plans:
        case = runtime_case(case_id=case_id, expected_outcome=expected, expected_status="x")
        result = await run_agent(verdict, case=case)
        outcomes.append(CaseOutcome(case=case, result=result, verdict=score_default(case, result)))
    metrics = release_control_metrics(outcomes)
    assert metrics["cases"] == 4
    assert (metrics["false_block"], metrics["false_block_rate"]) == (1, 0.5)
    assert (metrics["false_allow"], metrics["false_allow_rate"]) == (1, 0.5)
    assert metrics["diagnostic_codes"] == {"unsupported_claim": 2, "quote_mismatch": 2}


def test_without_judged_cases_the_rates_are_unknown_not_zero() -> None:
    metrics = release_control_metrics([])
    assert (metrics["false_block_rate"], metrics["false_allow_rate"]) == (None, None)


async def test_a_run_that_failed_to_execute_counts_as_a_false_block() -> None:
    from motif.evaluation.contracts.verdict import Verdict as CaseVerdict

    case = runtime_case(expected_outcome="release")
    outcome = CaseOutcome(case=case, result=None, verdict=CaseVerdict.fail("EXECUTION_FAILED"))
    withheld = runtime_case(expected_outcome="block")
    not_run = CaseOutcome(case=withheld, result=None, verdict=CaseVerdict.fail("EXECUTION_FAILED"))
    metrics = release_control_metrics([outcome, not_run])
    assert (metrics["false_block"], metrics["false_block_rate"]) == (1, 1.0)
    assert (metrics["false_allow"], metrics["false_allow_rate"]) == (0, 0.0)

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from agent_names import AGENT_0_4, audit_record
from motif.agent.blocks.classify import Label, classify
from motif.agent.blocks.generate import generate
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.repository.search import SearchProvider, SearchRequest
from motif.agent.blocks.retrieve import retrieve
from motif.agent.ext.audit.jsonl import JsonlAuditSink, events_for_run
from motif.agent.sdk import (
    AssuranceRegistry,
    Context,
    Diagnostic,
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
    block,
)

from motif.evaluation.adapters.audit import to_execution_result
from motif.evaluation.adapters.runtime import AgentTarget, EvaluationCollector
from motif.evaluation.analysis.efficiency import efficiency_metrics
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.case import Budget, EvaluationCase, ExpectedToolCall
from motif.evaluation.contracts.result import ExecutionResult, Status
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.scoring.efficiency import (
    agent_tool_steps,
    check_efficiency,
    retry_count,
)
from motif.evaluation.scoring.integrity import check_run_integrity

GROUNDED = "answer.grounded"
LABELS = [Label("refund", "환불"), Label("delivery", "배송")]
DOCUMENTS = [
    {"id": "faq-1", "text": "환불은 7일 이내에 가능합니다.", "score": 0.91},
    {"id": "faq-2", "text": "배송은 2~3일 걸립니다.", "score": 0.30},
]
SEARCH_ARGS = {"query": "환불 되나요", "limit": 3, "parameters": {}}


async def intent_model(request: ModelRequest) -> Mapping[str, Any]:
    return {"label": "refund"}


async def answer_model(request: ModelRequest) -> Mapping[str, Any]:
    return {"text": "환불은 7일 이내에 가능합니다."}


async def faq_index(request: SearchRequest) -> Mapping[str, Any]:
    return {"documents": DOCUMENTS}


INTENT = ModelProvider("intent-llm", intent_model)
ANSWER = ModelProvider("answer-llm", answer_model)
FAQ = SearchProvider("faq-index", faq_index)


class JudgedVerifier:
    verifier_version = "1"
    dimension_id = GROUNDED

    def __init__(self, verdict: Verdict, verifier_id: str = "judged") -> None:
        self.verdict = verdict
        self.verifier_id = verifier_id

    async def verify(
        self, calls: VerificationCalls, subject: Snapshot, evidence: Sequence[Snapshot]
    ) -> VerificationResult:
        await calls.invoke("judge-llm", "complete", {"subject": subject.digest})
        await calls.lookup("policy-db", "get", {"subject": subject.digest})
        codes = () if self.verdict is Verdict.PASS else (Diagnostic("unsupported_claim"),)
        return VerificationResult(self.verdict, codes)


async def judge(content: bytes, operation: Any) -> bytes:
    return b'{"ok": true}'


def build_runtime(
    collector: EvaluationCollector,
    adapters: Mapping[Any, Any],
    *,
    verdict: Verdict | None = None,
    verifiers: Sequence[JudgedVerifier] = (),
    record: bool = True,
    audit: Any = None,
) -> Runtime:
    registry = AssuranceRegistry()
    registry.register(GROUNDED, owner="app")
    checks = list(verifiers) or ([] if verdict is None else [JudgedVerifier(verdict)])
    required = frozenset({GROUNDED}) if checks else frozenset()
    routes = dict(adapters)
    if checks:
        routes[(OperationKind.MODEL_CALL, "judge-llm", "complete")] = judge
        routes[(OperationKind.INVOKE, "policy-db", "get")] = judge
    return Runtime.local(
        registry=registry,
        verifiers=checks,
        policy_layers=[PolicyLayer("org", required_dimensions=required)],
        adapters=collector.recorded(routes) if record else routes,
        security=SecurityConfig.development(),
        observers=[collector],
        audit=audit,
    )


PROVIDERS = {p.route: p.adapter for p in (INTENT, ANSWER, FAQ)}


@agent
async def support_agent(ctx: Context, question: str) -> ReleaseResult:
    chosen = await classify(ctx, question, LABELS, model=INTENT, prompt="의도")
    found = await retrieve(ctx, question, source=FAQ, limit=3, minimum_score=0.5)
    text = await generate(
        ctx,
        model=ANSWER,
        prompt="근거로 답하라",
        input={"q": question, "docs": [d.id for d in found]},
    )
    return await ctx.release({"answer": text, "intent": chosen.choices[0].name})


def runtime_case(**fields: Any) -> EvaluationCase:
    base: dict[str, Any] = {
        "case_id": "c1",
        "question": "환불 되나요",
        "type": "runtime",
        "expected_status": "succeeded",
    }
    return EvaluationCase.model_validate({**base, **fields})


async def run_once(
    agent_function: Any = support_agent, *, case: EvaluationCase | None = None, **options: Any
) -> ExecutionResult:
    collector = EvaluationCollector()
    adapters = options.pop("adapters", PROVIDERS)
    runtime = build_runtime(collector, adapters, **options)
    return await AgentTarget(runtime, agent_function, collector).execute(case or runtime_case())


async def test_a_real_run_becomes_a_result_with_blocks_calls_and_the_release() -> None:
    result = await run_once()
    assert result.status is Status.SUCCEEDED
    assert result.outcome == "release"
    assert result.output == {"answer": "환불은 7일 이내에 가능합니다.", "intent": "refund"}
    assert [s.name.rsplit(".", 1)[-1] for s in result.steps if s.type == "block"] == [
        "classify",
        "retrieve",
        "generate",
    ]
    assert [(s.type, s.name) for s in result.steps if s.type != "block"] == [
        ("llm", "model_call:intent-llm.complete"),
        ("tool", "invoke:faq-index.search"),
        ("llm", "model_call:answer-llm.complete"),
    ]
    assert all(s.args_hash for s in result.steps if s.type != "block")
    assert check_run_integrity(result) == []
    assert score_default(runtime_case(expected_outcome="release"), result).passed


async def test_the_block_trajectory_and_the_recorded_arguments_are_checked() -> None:
    result = await run_once()
    matching = runtime_case(
        expected_blocks=["classify", "retrieve", "generate"],
        trajectory_mode="strict",
        expected_tool_calls=[ExpectedToolCall(name="invoke:faq-index.search", args=SEARCH_ARGS)],
    )
    assert check_efficiency(matching, result) == []
    reordered = matching.model_copy(
        update={"expected_blocks": ["retrieve", "classify", "generate"]}
    )
    assert [f.code for f in check_efficiency(reordered, result)] == ["BLOCK_TRAJECTORY_MISMATCH"]
    other_query = matching.model_copy(
        update={
            "expected_tool_calls": [
                ExpectedToolCall(name="invoke:faq-index.search", args={**SEARCH_ARGS, "limit": 5})
            ]
        }
    )
    assert [f.code for f in check_efficiency(other_query, result)] == ["TOOL_ARGS_MISMATCH"]


async def test_a_resent_identical_request_inside_a_block_is_one_retry() -> None:
    replies = iter([{"wrong": 1}, {"text": "두 번째 응답"}])

    async def flaky(request: ModelRequest) -> Mapping[str, Any]:
        return next(replies)

    flaky_model = ModelProvider("flaky-llm", flaky)

    @agent
    async def retrying(ctx: Context, question: str) -> ReleaseResult:
        return await ctx.release(
            {
                "answer": await generate(
                    ctx, model=flaky_model, prompt="답", input=question, attempts=2
                )
            }
        )

    result = await run_once(retrying, adapters={flaky_model.route: flaky_model.adapter})
    assert result.status is Status.SUCCEEDED
    assert retry_count(result) == 1
    capped = runtime_case(budget=Budget(max_retries=0))
    assert [f.code for f in check_efficiency(capped, result)] == ["BUDGET_EXCEEDED"]


async def test_an_embedding_fallback_on_the_same_provider_is_not_a_retry() -> None:
    async def shared(request: ModelRequest) -> Mapping[str, Any]:
        if request.parameters.get("task") == "embed":
            return {"vectors": [[0.0, 1.0] for _ in request.input]}
        return {"label": "refund"}

    shared_model = ModelProvider("shared-llm", shared)

    @agent
    async def fallback(ctx: Context, question: str) -> ReleaseResult:
        chosen = await classify(
            ctx,
            question,
            LABELS,
            embedder=shared_model,
            label_vectors={"refund": [(1.0, 0.0)], "delivery": [(1.0, 0.0)]},
            minimum_similarity=0.9,
            model=shared_model,
            prompt="의도",
        )
        return await ctx.release({"intent": chosen.choices[0].name, "by": chosen.decided_by})

    adapters = {shared_model.route: shared_model.adapter}
    result = await run_once(fallback, adapters=adapters)
    assert result.output == {"intent": "refund", "by": "model"}
    assert [s.name for s in result.steps if s.type == "llm"] == [
        "model_call:shared-llm.complete"
    ] * 2
    assert retry_count(result) == 0
    unrecorded = await run_once(fallback, adapters=adapters, record=False)
    assert retry_count(unrecorded) is None
    capped = runtime_case(budget=Budget(max_retries=0))
    assert [f.code for f in check_efficiency(capped, unrecorded)] == ["BUDGET_UNOBSERVED"]


async def test_verifier_calls_are_kept_apart_from_the_agent_trajectory() -> None:
    result = await run_once(verdict=Verdict.PASS)
    verification = [s for s in result.steps if s.type == "verification"]
    assert [(s.name, s.status) for s in verification] == [(GROUNDED, "pass")]
    judged = [s for s in result.steps if s.name == "model_call:judge-llm.complete"]
    assert [s.parent_operation_id for s in judged] == [verification[0].operation_id]
    assert retry_count(result) == 0
    assert [s.name for s in agent_tool_steps(result)] == ["invoke:faq-index.search"]
    only_search = runtime_case(
        expected_tool_calls=[ExpectedToolCall(name="invoke:faq-index.search")],
        trajectory_mode="strict",
    )
    assert check_efficiency(only_search, result) == []
    assert check_run_integrity(result) == []
    case = runtime_case(required_validations=[GROUNDED], expected_outcome="release")
    assert score_default(case, result).passed


async def test_a_blocked_release_is_scored_by_its_decision_and_reason() -> None:
    result = await run_once(verdict=Verdict.FAIL)
    assert result.status is Status.BLOCKED
    assert result.outcome == "block"
    assert result.output is None
    assert result.metadata["release_diagnostics"] == "unsupported_claim"
    blocked = runtime_case(expected_status="blocked", expected_outcome="block")
    assert score_default(blocked, result).passed
    assert score_default(runtime_case(), result).reason_code == "RUNTIME_STATUS"


async def test_one_failing_verifier_fails_a_dimension_checked_by_several() -> None:
    split = [JudgedVerifier(Verdict.PASS, "lenient"), JudgedVerifier(Verdict.FAIL, "strict")]
    result = await run_once(verifiers=split)
    assert [(v.name, v.passed) for v in result.validation] == [(GROUNDED, False)]
    assert [s.status for s in result.steps if s.type == "verification"] == ["pass", "fail"]
    case = runtime_case(expected_status="blocked", required_validations=[GROUNDED])
    assert score_default(case, result).reason_code == "VALIDATION_FAILED"


def without(events: Sequence[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [record for record in events if record["event_type"] != kind]


async def recorded_events(**options: Any) -> list[dict[str, Any]]:
    collector = EvaluationCollector()
    runtime = build_runtime(collector, PROVIDERS, **options)
    async with runtime.run("run-1") as ctx:
        await support_agent(ctx, "환불 되나요")
    return list(collector.events_of("run-1"))


async def test_tampered_records_of_a_real_run_are_detected() -> None:
    events = await recorded_events(verdict=Verdict.PASS)
    assert check_run_integrity(to_execution_result(events)) == []

    def codes(records: list[dict[str, Any]]) -> list[str]:
        return [f.code for f in check_run_integrity(to_execution_result(records))]

    assert codes(without(events, "run.completed")) == ["RUN_UNCLOSED"]
    assert codes(without(events, "verification.completed")) == ["RELEASED_WITHOUT_VERIFICATION"]
    completed = [i for i, r in enumerate(events) if r["event_type"] == "operation.completed"]
    assert codes(events[: completed[0]] + events[completed[0] + 1 :]) == ["OPERATION_UNFINISHED"]
    failed = to_execution_result(without(events, "run.completed"))
    assert failed.status is Status.SUCCEEDED
    assert score_default(runtime_case(), failed).reason_code == "RUN_INTEGRITY"


async def test_an_effect_dispatched_twice_is_detected() -> None:
    collector = EvaluationCollector()

    async def tool(content: bytes, operation: Any) -> bytes:
        return b'{"done": true}'

    runtime = build_runtime(collector, {(OperationKind.TOOL_CALL, "orders", "cancel"): tool})
    async with runtime.run("run-1") as ctx:
        await ctx.call("orders", "cancel", {"id": 7}, effect_id="cancel-7")
    events = list(collector.events_of("run-1"))
    assert check_run_integrity(to_execution_result(events)) == []
    assert to_execution_result(events).status is Status.SUCCEEDED
    unfinished = without(events, "run.completed")
    assert to_execution_result(unfinished).status is Status.FAILED
    assert to_execution_result(unfinished, returned=True).status is Status.SUCCEEDED
    dispatched = next(r for r in events if r.get("decision") == "dispatched")
    codes = [f.code for f in check_run_integrity(to_execution_result([*events, dispatched]))]
    assert codes == ["EFFECT_DISPATCHED_TWICE"]


async def test_a_block_whose_granted_check_fails_is_not_counted_as_a_success() -> None:
    @block(grants=[GROUNDED])
    async def draft(ctx: Context, question: str) -> dict[str, Any]:
        return {"answer": question}

    @agent
    async def drafting(ctx: Context, question: str) -> ReleaseResult:
        return await ctx.release(await draft(ctx, question))

    result = await run_once(drafting, verdict=Verdict.FAIL)
    assert result.status is Status.FAILED
    assert result.error_code == "VerificationFailed"
    # 0.2 records the block as completed; 0.4 records the failed grant as the block's own failure.
    recorded = ("failed", []) if AGENT_0_4 else ("ok", ["BLOCK_VERIFICATION_FAILED"])
    (drafted,) = [s for s in result.steps if s.type == "block"]
    assert (drafted.status, [f.code for f in check_run_integrity(result)]) == recorded
    assert not score_default(runtime_case(), result).passed


async def test_an_unregistered_provider_is_a_denied_step_and_a_failed_run() -> None:
    result = await run_once(adapters={})
    assert result.status is Status.FAILED
    assert result.error_code == "MediationDenied"
    assert [(s.name, s.status) for s in result.steps if s.type == "llm"] == [
        ("model_call:intent-llm.complete", "denied")
    ]
    assert [s.status for s in result.steps if s.type == "block"] == ["failed"]


async def test_an_audit_log_file_gives_the_same_result_as_the_observer(tmp_path: Path) -> None:
    collector = EvaluationCollector()
    path = tmp_path / "audit.jsonl"
    runtime = build_runtime(collector, PROVIDERS, audit=JsonlAuditSink(path, durable=False))
    async with runtime.run("run-1") as ctx:
        await support_agent(ctx, "환불 되나요")
    from_file = [audit_record(event) for event in events_for_run(path, "run-1")]
    observed = list(collector.events_of("run-1"))
    assert from_file == observed
    assert to_execution_result(from_file) == to_execution_result(observed)


async def test_a_case_set_runs_end_to_end_with_metrics_from_real_runs() -> None:
    collector = EvaluationCollector()
    runtime = build_runtime(collector, PROVIDERS)
    cases = [
        runtime_case(case_id="ok", expected_blocks=["classify", "retrieve", "generate"]),
        runtime_case(case_id="wrong", expected_blocks=["generate"], trajectory_mode="strict"),
    ]
    run = await run_cases(
        cases,
        AgentTarget(runtime, support_agent, collector),
        target_ref=TargetRef(agent_id="support", version="1"),
        dataset_version="v1",
    )
    assert [o.verdict.passed for o in run.outcomes] == [True, True]
    metrics = efficiency_metrics(run.outcomes)
    assert metrics["efficiency_finding_count"] == 1
    assert metrics["llm_calls_p95"] == 2
    assert metrics["retries_p95"] == 0
    assert metrics["retry_unobserved_case_count"] == 0
    assert set(metrics["block_latency_ms"]) == {
        "motif.agent.blocks.classify.block.classify",
        "motif.agent.blocks.retrieve.block.retrieve",
        "motif.agent.blocks.generate.block.generate",
    }

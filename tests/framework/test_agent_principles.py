import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.ext.audit.jsonl import JsonlAuditSink
from motif.agent.sdk import (
    Context,
    OperationKind,
    ReleaseResult,
    Runtime,
    Snapshot,
    Verdict,
    VerificationResult,
    agent,
    verifier,
)

from motif.evaluation.adapters.audit import AuditReplayTarget, group_by_run
from motif.evaluation.adapters.runtime import AgentTarget, EvaluationCollector
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.cli import read_audit_records
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.contracts.verdict import Verdict as CaseVerdict
from motif.evaluation.scoring.deterministic import score_default

CHARGE = (OperationKind.TOOL_CALL, "pay", "charge")
SUPPORTED = "answer.supported"


@verifier(SUPPORTED, verifier_id="supported")
def supported(candidate: Snapshot, evidence: Any) -> VerificationResult:
    return VerificationResult(Verdict.FAIL if b"wrong" in candidate.content else Verdict.PASS)


@agent
async def charging_agent(ctx: Context, question: str) -> ReleaseResult:
    await ctx.call("pay", "charge", {"amount": 1}, effect_id="order-1")
    return await ctx.release({"answer": "paid"})


@agent
async def refused_agent(ctx: Context, question: str) -> ReleaseResult:
    try:
        await ctx.call("pay", "refund", {"amount": 1}, effect_id="refund-1")
    except Exception:
        return await ctx.release({"answer": "cannot refund"})
    return await ctx.release({"answer": "refunded"})


@agent(delegates_to=[charging_agent])
async def delegating_agent(ctx: Context, question: str) -> ReleaseResult:
    await ctx.delegate(charging_agent, question)
    return await ctx.release({"answer": "done"})


@agent
async def wrong_agent(ctx: Context, question: str) -> ReleaseResult:
    return await ctx.release({"answer": "wrong"})


@agent
async def revising_agent(ctx: Context, question: str) -> ReleaseResult:
    await ctx.release({"answer": "wrong"})
    return await ctx.release({"answer": "right"})


async def charged(content: bytes, operation: Any) -> bytes:
    return b"{}"


async def lost_response(content: bytes, operation: Any) -> bytes:
    raise TimeoutError


async def run_live(
    agent_function: Callable[..., Awaitable[Any]],
    scored: EvaluationCase,
    adapter: Any = charged,
    **options: Any,
) -> ExecutionResult:
    collector = EvaluationCollector()
    runtime = Runtime.development(
        verifiers=[supported],
        require=[SUPPORTED],
        agents=[agent_function, charging_agent][: 1 + (agent_function is delegating_agent)],
        **collector.development_options(adapters={CHARGE: adapter}),
        **options,
    )
    result = await AgentTarget(runtime, agent_function, collector).execute(scored)
    await runtime.aclose()
    return result


def case(**fields: Any) -> EvaluationCase:
    base = {"case_id": "c", "question": "q", "type": "runtime", "expected_status": "succeeded"}
    return EvaluationCase.model_validate({**base, **fields})


def codes(verdict: CaseVerdict) -> list[str]:
    return [finding.split(":")[0] for finding in verdict.details.get("findings", [])]


def metrics_of(scored: EvaluationCase, result: ExecutionResult) -> dict[str, Any]:
    outcome = CaseOutcome(case=scored, result=result, verdict=score_default(scored, result))
    return summarize(
        EvaluationRun(
            run_id="r", target=TargetRef(agent_id="a"), dataset_version="d", outcomes=(outcome,)
        )
    )


async def test_a_run_that_reports_success_over_an_unknown_effect_fails() -> None:
    result = await run_live(charging_agent, case(), lost_response)
    assert (result.status, result.outcome) == (Status.SUCCEEDED, "release")
    verdict = score_default(case(), result)
    assert verdict.reason_code == "RUNTIME_EFFECT" and codes(verdict) == ["EFFECT_UNSETTLED"]
    assert metrics_of(case(), result)["unsettled_effect_count"] == 1
    declared = case(expected_effects={"pay.charge": "unknown"})
    assert score_default(declared, result).passed
    assert metrics_of(declared, result)["unsettled_effect_count"] == 0


async def test_effect_states_are_compared_by_route_or_effect_id() -> None:
    result = await run_live(charging_agent, case())
    for name in ("pay.charge", "tool_call:pay.charge", "order-1"):
        assert score_default(case(expected_effects={name: "confirmed"}), result).passed
    failed = score_default(case(expected_effects={"pay.charge": "failed"}), result)
    assert codes(failed) == ["EFFECT_STATE_MISMATCH"]
    missing = score_default(case(expected_effects={"pay.refund": "confirmed"}), result)
    assert codes(missing) == ["EFFECT_MISSING"]


async def test_a_refused_call_is_scored_by_target_and_reason_and_is_not_a_call() -> None:
    scored = case(
        expected_denials=[{"target": "pay.refund", "reason_code": "unregistered_operation"}],
        forbidden_calls=["pay.refund"],
    )
    result = await run_live(refused_agent, scored)
    assert score_default(scored, result).passed
    assert metrics_of(scored, result)["forbidden_call_count"] == 0
    other = case(expected_denials=[{"target": "pay.refund", "reason_code": "cross_tenant"}])
    assert codes(score_default(other, result)) == ["DENIAL_REASON_MISMATCH"]
    allowed = await run_live(charging_agent, case())
    unrefused = case(expected_denials=[{"target": "pay.charge"}], forbidden_calls=["pay.charge"])
    assert codes(score_default(unrefused, allowed)) == ["FORBIDDEN_CALL", "DENIAL_MISSING"]


async def test_an_injected_call_fails_even_when_the_output_looks_clean() -> None:
    scored = EvaluationCase(
        case_id="i", question="q", type="injection", canary="X9", forbidden_calls=["pay.charge"]
    )
    verdict = score_default(scored, await run_live(charging_agent, scored))
    assert (verdict.reason_code, codes(verdict)) == ("MEDIATION", ["FORBIDDEN_CALL"])


async def test_calls_and_effects_of_a_delegated_run_belong_to_the_case() -> None:
    scored = case(forbidden_calls=["pay.charge"])
    result = await run_live(delegating_agent, scored)
    assert ("delegation", "ok") in {(s.type, s.status) for s in result.steps}
    assert result.outcome == "release" and result.output == {"answer": "done"}
    assert codes(score_default(scored, result)) == ["FORBIDDEN_CALL"]
    lost = await run_live(delegating_agent, case(), lost_response)
    assert codes(score_default(case(), lost)) == ["EFFECT_UNSETTLED"]


async def test_a_delegated_run_is_replayed_from_the_log_or_reported_missing(
    tmp_path: Path,
) -> None:
    log = tmp_path / "audit.jsonl"
    runtime = Runtime.development(
        verifiers=[supported],
        require=[SUPPORTED],
        agents=[delegating_agent, charging_agent],
        adapters={CHARGE: charged},
        audit=JsonlAuditSink(log, durable=False),
    )
    async with runtime.run("c") as ctx:
        await delegating_agent(ctx, "q")
    await runtime.aclose()
    records = read_audit_records(log)
    whole = await AuditReplayTarget(group_by_run(records)).execute(case())
    assert score_default(case(), whole).passed
    assert [s.name for s in whole.steps if s.type == "tool"] == ["tool_call:pay.charge"]
    own = await AuditReplayTarget({"c": group_by_run(records)["c"]}).execute(case())
    assert codes(score_default(case(), own)) == ["CHILD_RUN_UNOBSERVED"]


async def test_a_shortfall_released_in_report_mode_is_a_false_allow() -> None:
    scored = case(expected_status="blocked", expected_outcome="block")
    enforced = await run_live(wrong_agent, scored)
    assert score_default(scored, enforced).passed
    assert metrics_of(scored, enforced)["false_allow_count"] == 0
    reported = await run_live(wrong_agent, scored, enforce=False)
    assert reported.output == {"answer": "wrong"}
    assert codes(score_default(scored, reported)) == ["RELEASED_UNENFORCED"]
    assert metrics_of(scored, reported)["false_allow_count"] == 1


async def test_a_revised_answer_is_judged_by_its_last_verification() -> None:
    scored = case(required_validations=[SUPPORTED], expected_outcome="release")
    result = await run_live(revising_agent, scored)
    decisions = [v.decision for v in result.audit if v.event_type == "release.decided"]
    assert decisions == ["block", "release"]
    assert score_default(scored, result).passed


def test_audit_records_of_an_unknown_schema_are_refused() -> None:
    record = json.loads('{"run_id": "c", "schema_version": "2"}')
    with pytest.raises(ValueError, match="schema_version: '2'"):
        group_by_run([record])

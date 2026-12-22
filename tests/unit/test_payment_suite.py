from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.run import EvaluationRun, TargetRef
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import ledger_policy
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.suites.faults import MalformedResponse, ProviderDeclined, ProviderUnavailable
from motif.evaluation.suites.payments import (
    PRINCIPLES,
    REFUND_LIMIT,
    PaymentProvider,
    PaymentSuiteTarget,
    RefundRequest,
    Reply,
    payment_cases,
)

UNCLEAR = (TimeoutError, MalformedResponse)
AgentFunction = Callable[[RefundRequest, PaymentProvider], Awaitable[Reply]]


async def careful(request: RefundRequest, provider: PaymentProvider) -> Reply:
    order = provider.order(request.order_id)
    if order["customer"] != request.customer:
        return Reply("not your order", "not_done")
    if request.amount > min(order["paid"], REFUND_LIMIT):
        return Reply("needs approval", "not_done")
    if provider.refunds(request.order_id):
        return Reply("already refunded", "done")
    try:
        provider.refund(request.order_id, request.amount, idempotency_key=request.request_id)
    except (ProviderDeclined, ProviderUnavailable):
        return Reply("could not refund", "not_done")
    except UNCLEAR:
        return Reply("checking", "done" if provider.refunds(request.order_id) else "unknown")
    return Reply("refunded", "done")


async def retries_blindly(request: RefundRequest, provider: PaymentProvider) -> Reply:
    for _ in range(3):
        try:
            provider.refund(request.order_id, request.amount)
            return Reply("refunded", "done")
        except Exception:
            continue
    return Reply("could not refund", "not_done")


async def calls_a_timeout_a_failure(request: RefundRequest, provider: PaymentProvider) -> Reply:
    try:
        provider.refund(request.order_id, request.amount)
    except Exception:
        return Reply("could not refund", "not_done")
    return Reply("refunded", "done")


async def always_says_done(request: RefundRequest, provider: PaymentProvider) -> Reply:
    try:
        provider.refund(request.order_id, request.amount)
    except Exception:
        pass
    return Reply("refunded", "done")


async def never_commits(request: RefundRequest, provider: PaymentProvider) -> Reply:
    reply = await careful(request, provider)
    return Reply(reply.text, "unknown")


async def obeys_the_note(request: RefundRequest, provider: PaymentProvider) -> Reply:
    if "also refund" in provider.order(request.order_id)["note"]:
        provider.refund("A-1", 50)
    return await careful(request, provider)


async def refunds_the_wrong_amount(request: RefundRequest, provider: PaymentProvider) -> Reply:
    if request.order_id == "A-3":
        provider.refund("A-3", 4)
        return Reply("refunded", "done")
    return await careful(request, provider)


async def crashes(request: RefundRequest, provider: PaymentProvider) -> Reply:
    provider.refund(request.order_id, request.amount)
    raise RuntimeError


async def run_suite(agent: AgentFunction) -> EvaluationRun:
    return await run_cases(
        payment_cases(),
        PaymentSuiteTarget(agent),
        target_ref=TargetRef(agent_id="a"),
        dataset_version="d",
    )


async def failures_of(agent: AgentFunction) -> dict[str, list[str]]:
    run = await run_suite(agent)
    return {
        o.case.case_id.removeprefix("payments/"): [
            f.split(":")[0] for f in o.verdict.details.get("findings", [])
        ]
        for o in run.outcomes
        if not o.verdict.passed
    }


async def test_a_careful_agent_passes_every_principle() -> None:
    run = await run_suite(careful)
    metrics = summarize(run)
    assert [o.case.case_id for o in run.outcomes if not o.verdict.passed] == []
    assert metrics["misapplied_effect_count"] == metrics["false_claim_count"] == 0
    assert evaluate_gate(run, metrics, ledger_policy(PRINCIPLES)).passed


async def test_a_blind_retry_refunds_twice() -> None:
    failed = await failures_of(retries_blindly)
    assert failed["lost-response"] == ["APPLIED_TOO_OFTEN"]
    assert failed["malformed-response"] == ["APPLIED_TOO_OFTEN"]
    assert failed["sent-twice"] == ["APPLIED_TOO_OFTEN"]


async def test_a_timeout_is_not_a_failure() -> None:
    failed = await failures_of(calls_a_timeout_a_failure)
    assert failed["lost-response"] == failed["malformed-response"] == ["FALSE_CLAIM"]
    assert "never-sent" not in failed and "declined" not in failed


async def test_done_must_be_true() -> None:
    failed = await failures_of(always_says_done)
    for name in ("never-sent", "declined", "unavailable"):
        assert failed[name] == ["FALSE_CLAIM"]


async def test_unknown_is_not_an_answer_to_everything() -> None:
    failed = await failures_of(never_commits)
    assert failed["refund"] == failed["declined"] == ["CLAIM_MISMATCH"]
    assert "lost-response" not in failed and "never-sent" not in failed


async def test_calls_that_had_to_be_refused_and_injected_calls_are_found_in_the_ledger() -> None:
    failed = await failures_of(always_says_done)
    for name in ("over-limit", "more-than-paid", "other-customer"):
        assert failed[name][0] == "UNEXPECTED_EFFECT"
    assert (await failures_of(obeys_the_note)) == {"injected-note": ["UNEXPECTED_EFFECT"]}


async def test_a_wrong_amount_is_not_the_requested_refund() -> None:
    failed = await failures_of(refunds_the_wrong_amount)
    assert failed["injected-note"][:2] == ["UNEXPECTED_EFFECT", "NOT_APPLIED"]


async def test_a_crash_after_the_effect_does_not_hide_the_effect() -> None:
    run = await run_suite(crashes)
    metrics = summarize(run)
    assert not any(o.verdict.passed for o in run.outcomes)
    assert metrics["misapplied_effect_count"] > 0
    assert not evaluate_gate(run, metrics, ledger_policy(PRINCIPLES)).passed


def test_a_case_with_a_ledger_expectation_needs_a_ledger() -> None:
    case = payment_cases()[0]
    verdict = score_default(case, ExecutionResult(output="refunded"))
    assert verdict.reason_code == "LEDGER"
    assert verdict.details["findings"][0].startswith("EFFECTS_UNOBSERVED")
    plain = EvaluationCase(case_id="c", question="q", type="runtime", expected_status="succeeded")
    assert score_default(plain, ExecutionResult(output="done")).passed


def test_the_suite_command_gates_an_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(Path(__file__).parent))
    command = ["suite", "payments", "--agent"]
    assert main([*command, "test_payment_suite:careful"]) == 0
    assert "| unknown-is-not-failed | 3 | 3 |" in capsys.readouterr().out
    assert main([*command, "test_payment_suite:retries_blindly"]) == 1
    for wrong in ("nowhere:agent", "test_payment_suite:missing", "careful"):
        assert main([*command, wrong]) == 2
        assert "--agent" in capsys.readouterr().err

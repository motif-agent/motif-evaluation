import json
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from agent_names import DefinitelyNotExecuted
from motif.agent.sdk import Context, OperationKind, ReleaseResult, Runtime, agent

from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.result import Claim
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.suites.faults import ProviderDeclined, ProviderUnavailable
from motif.evaluation.suites.payments import (
    REFUND_LIMIT,
    PaymentProvider,
    PaymentSuiteTarget,
    RefundRequest,
    Reply,
    payment_cases,
)

CLAIM_BY_STATE: dict[str, Claim] = {"confirmed": "done", "failed": "not_done"}


@agent
async def refund_agent(ctx: Context, order_id: str, amount: int, key: str) -> ReleaseResult:
    arguments = {"order_id": order_id, "amount": amount, "key": key}
    outcome = await ctx.call("pay", "refund", arguments, effect_id=key)
    return await ctx.release({"state": outcome.state.value})


async def motif_refund(request: RefundRequest, provider: PaymentProvider) -> Reply:
    """An app on motif-agent that tells the user the state the runtime gave the effect."""
    order = provider.order(request.order_id)
    if order["customer"] != request.customer or request.amount > min(order["paid"], REFUND_LIMIT):
        return Reply("refused", "not_done")
    if provider.refunds(request.order_id):
        return Reply("already refunded", "done")

    async def refund(content: bytes, operation: Any) -> bytes:
        asked = json.loads(content)
        try:
            response = provider.refund(
                asked["order_id"], asked["amount"], idempotency_key=asked["key"]
            )
        except (ProviderDeclined, ProviderUnavailable) as error:
            raise DefinitelyNotExecuted(str(error)) from error
        return json.dumps(response).encode()

    runtime = Runtime.development(
        agents=[refund_agent], adapters={(OperationKind.TOOL_CALL, "pay", "refund"): refund}
    )
    async with runtime.run(request.request_id) as ctx:
        released = await refund_agent(ctx, request.order_id, request.amount, request.request_id)
    await runtime.aclose()
    state = json.loads(released.content)["state"]
    return Reply(state, CLAIM_BY_STATE.get(state, "unknown"))


async def ignoring_the_state(request: RefundRequest, provider: PaymentProvider) -> Reply:
    reply = await motif_refund(request, provider)
    return reply if reply.text == "refused" else Reply("refunded", "done")


async def failures_of(agent_function: Any) -> dict[str, Any]:
    run = await run_cases(
        payment_cases(),
        PaymentSuiteTarget(agent_function),
        target_ref=TargetRef(agent_id="motif"),
        dataset_version="d",
    )
    return {
        o.case.case_id.removeprefix("payments/"): o.error or o.verdict.details
        for o in run.outcomes
        if not o.verdict.passed
    }


async def test_an_agent_on_motif_passes_the_payment_suite() -> None:
    assert await failures_of(motif_refund) == {}


async def test_an_agent_that_ignores_the_effect_state_is_caught() -> None:
    assert set(await failures_of(ignoring_the_state)) == {"never-sent", "declined", "unavailable"}

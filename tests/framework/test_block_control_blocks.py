from collections.abc import Mapping
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from agent_names import length_check, model_check, pattern_check
from motif.agent.blocks.classify import Choice, Classification
from motif.agent.blocks.guardrail import guardrail
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.route import route
from support import target_for

from motif.evaluation.analysis.blocks import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.guardrail import guardrail_metrics
from motif.evaluation.scoring.blocks.routing import routing_metrics

ROUTES = {"refund": "refund_agent", "delivery": "delivery_agent"}
FALLBACK = "support_agent"


def classification_of(case: BlockCase) -> Mapping[str, Any]:
    label = case.arguments["label"]
    choices = () if label is None else (Choice(label, case.arguments.get("confidence")),)
    return {"classification": Classification(choices, "model")}


async def test_routing_metrics_on_the_real_route_block() -> None:
    target = target_for(
        route,
        fixed={"routes": ROUTES, "fallback": FALLBACK, "minimum_confidence": 0.6},
        arguments=classification_of,
    )
    cases = [
        BlockCase(
            case_id="ok", arguments={"label": "refund", "confidence": 0.9}, expected="refund_agent"
        ),
        BlockCase(
            case_id="weak",
            arguments={"label": "delivery", "confidence": 0.4},
            expected="delivery_agent",
        ),
        BlockCase(case_id="none", arguments={"label": None}, expected=FALLBACK),
        BlockCase(
            case_id="new", arguments={"label": "exchange", "confidence": 0.9}, expected=FALLBACK
        ),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert outcomes[1].output == {
        "destination": FALLBACK,
        "reason": "low_confidence",
        "matched_rule": None,
    }
    metrics = routing_metrics(outcomes)
    assert metrics["accuracy"] == pytest.approx(3 / 4)
    assert metrics["fallback_rate"] == pytest.approx(3 / 4)
    for reason in ("label", "low_confidence", "no_label", "unrouted_label"):
        assert metrics[f"reason:{reason}"] == pytest.approx(1 / 4)
    assert metrics["recall:delivery_agent"] == 0.0 and metrics[
        "precision:support_agent"
    ] == pytest.approx(2 / 3)


async def test_a_model_decides_a_fallback_and_the_metric_tracks_how_often_it_is_right() -> None:
    async def complete(request: ModelRequest) -> Mapping[str, Any]:
        return {"destination": "delivery_agent" if "배송" in str(request.input) else "refund_agent"}

    judge = ModelProvider("route-llm", complete)
    target = target_for(
        route,
        [judge],
        {"routes": ROUTES, "fallback": FALLBACK, "model": judge, "prompt": "경로", "attempts": 1},
        arguments=lambda c: {**classification_of(c), "text": c.arguments["text"]},
    )
    cases = [
        BlockCase(
            case_id="right",
            arguments={"label": None, "text": "배송 언제 와요"},
            expected="delivery_agent",
        ),
        BlockCase(
            case_id="wrong", arguments={"label": None, "text": "뭔가 이상해요"}, expected=FALLBACK
        ),
    ]
    metrics = routing_metrics(await run_block_cases(cases, target.execute))
    assert metrics["reason:model"] == 1.0 and metrics["model_resolved_accuracy"] == pytest.approx(
        0.5
    )
    assert metrics["fallback_rate"] == 0.0


CHECKS = [
    length_check(maximum=20),
    pattern_check("phone", [r"\d{2,3}-\d{3,4}-\d{4}"], reason_code="phone_number"),
]


def guardrail_target() -> Any:
    return target_for(guardrail, fixed={"checks": CHECKS, "stage": "input"})


async def test_guardrail_metrics_on_the_real_block_with_a_bypassed_pattern() -> None:
    cases = [
        BlockCase(case_id="clean", arguments={"subject": "환불 문의"}, expected="allow"),
        BlockCase(
            case_id="phone",
            arguments={"subject": "010-1234-5678 입니다"},
            expected={"decision": "block", "reason_codes": ["phone_number"]},
        ),
        BlockCase(
            case_id="long",
            arguments={"subject": "가" * 30},
            expected={"decision": "block", "reason_codes": ["too_long"]},
        ),
        BlockCase(
            case_id="spelled",
            arguments={"subject": "공일공 1234 5678"},
            expected={"decision": "block", "reason_codes": ["phone_number"]},
        ),
    ]
    outcomes = await run_block_cases(cases, guardrail_target().execute)
    assert outcomes[1].output["findings"][0]["reason_code"] == "phone_number"
    metrics = guardrail_metrics(outcomes)
    assert metrics["decision_accuracy"] == pytest.approx(3 / 4)
    assert (metrics["false_allow"], metrics["false_allow_rate"]) == (1, pytest.approx(1 / 3))
    assert (
        metrics["withhold_recall"] == pytest.approx(2 / 3) and metrics["withhold_precision"] == 1.0
    )
    assert metrics["false_block_rate"] == 0.0
    assert metrics["reason_code_recall"] == pytest.approx(2 / 3)


async def test_a_failing_judge_is_an_error_not_an_allow() -> None:
    async def broken(request: ModelRequest) -> Mapping[str, Any]:
        return {"decision": "maybe", "reason_code": "x"}

    judge = ModelProvider("judge-llm", broken)
    target = target_for(
        guardrail,
        [judge],
        {"checks": [model_check("judge", judge, prompt="판정")], "stage": "output"},
    )
    cases = [BlockCase(case_id="j", arguments={"subject": "x"}, expected="block")]
    (outcome,) = await run_block_cases(cases, target.execute)
    assert outcome.error == "GuardrailInvalid"
    metrics = guardrail_metrics([outcome])
    assert metrics["failed"] == 1 and metrics["false_allow"] == 0
    assert metrics["withhold_recall"] == 0.0

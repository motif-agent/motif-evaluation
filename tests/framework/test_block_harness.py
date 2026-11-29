from collections.abc import Mapping
from datetime import date
from typing import Any

import pytest

pytest.importorskip("motif.agent")

from motif.agent.blocks.calculate import calculate
from motif.agent.blocks.classify import Label, classify
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest
from motif.agent.blocks.resolve_date import resolve_date
from motif.agent.sdk import AssuranceRegistry, PolicyLayer, Runtime, SecurityConfig

from motif.evaluation.adapters.motif_agent_runtime import BlockTarget, EvaluationCollector
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.efficiency import retry_count

LABELS = [Label("refund", "환불"), Label("delivery", "배송")]


def build_runtime(
    collector: EvaluationCollector, providers: tuple[ModelProvider, ...] = ()
) -> Runtime:
    return Runtime.local(
        registry=AssuranceRegistry(),
        verifiers=[],
        policy_layers=[PolicyLayer("org")],
        adapters=collector.recorded({p.route: p.adapter for p in providers}),
        security=SecurityConfig.development(),
        observers=[collector],
    )


async def test_a_block_without_external_calls_returns_a_plain_value_per_case() -> None:
    collector = EvaluationCollector()
    target = BlockTarget(build_runtime(collector), calculate, collector)
    cases = [
        BlockCase(
            case_id="sum",
            arguments={"expression": "a + b", "variables": {"a": 1, "b": 2}},
            expected="3",
        ),
        BlockCase(case_id="bad", arguments={"expression": "import os"}),
    ]
    good, bad = await run_block_cases(cases, target.execute)
    assert (good.output, good.error) == ("3", None)
    assert good.result is not None and [s.type for s in good.result.steps] == ["block"]
    assert bad.succeeded is False and bad.output is None
    assert bad.result is not None and [s.status for s in bad.result.steps] == ["failed"]


async def test_fixed_objects_and_case_arguments_reach_the_block_and_dataclasses_become_dicts() -> (
    None
):
    async def complete(request: ModelRequest) -> Mapping[str, Any]:
        return {"label": "refund"}

    model = ModelProvider("intent-llm", complete)
    collector = EvaluationCollector()
    target = BlockTarget(
        build_runtime(collector, (model,)),
        classify,
        collector,
        fixed={"labels": LABELS, "model": model, "prompt": "의도"},
    )
    (outcome,) = await run_block_cases(
        [BlockCase(case_id="c", arguments={"text": "환불 되나요"})], target.execute
    )
    assert outcome.output == {
        "choices": [{"name": "refund", "confidence": None}],
        "decided_by": "model",
    }
    assert outcome.result is not None and retry_count(outcome.result) == 0


async def test_dates_are_iso_strings() -> None:
    collector = EvaluationCollector()
    target = BlockTarget(
        build_runtime(collector), resolve_date, collector, fixed={"today": date(2026, 11, 26)}
    )
    (outcome,) = await run_block_cases(
        [BlockCase(case_id="d", arguments={"expression": "내일"})], target.execute
    )
    assert outcome.output == {"value": "2026-11-27", "decided_by": "rules"}


async def test_a_timeout_is_an_error_not_a_pass() -> None:
    async def never(case: BlockCase) -> Any:
        import asyncio

        await asyncio.sleep(1)

    (outcome,) = await run_block_cases([BlockCase(case_id="t")], never, timeout_s=0.01)
    assert outcome.error == "TimeoutError"

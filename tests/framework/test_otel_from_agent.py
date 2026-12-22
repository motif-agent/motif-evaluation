from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")
pytest.importorskip("opentelemetry.sdk")

from motif.agent.ext.integrations.otel import OtelBridge
from motif.agent.sdk import Runtime
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from test_agent_principles import (
    CHARGE,
    SUPPORTED,
    case,
    charged,
    charging_agent,
    delegating_agent,
    lost_response,
    refused_agent,
    revising_agent,
    supported,
    wrong_agent,
)

from motif.evaluation.adapters.audit import AuditReplayTarget, group_by_run
from motif.evaluation.adapters.otel import OtelTarget
from motif.evaluation.adapters.runtime import EvaluationCollector
from motif.evaluation.adapters.spans import read_spans
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.scoring.deterministic import score_default

DENIED = case(expected_denials=[{"target": "pay.refund"}], forbidden_calls=["pay.refund"])
BLOCKED = case(expected_status="blocked", expected_outcome="block")
REVISED = case(required_validations=[SUPPORTED], expected_outcome="release")
SCENARIOS: dict[str, tuple[Any, EvaluationCase, dict[str, Any]]] = {
    "charged": (charging_agent, case(expected_effects={"pay.charge": "confirmed"}), {}),
    "lost": (charging_agent, case(), {"adapter": lost_response}),
    "refused": (refused_agent, DENIED, {}),
    "forbidden": (charging_agent, case(forbidden_calls=["pay.charge"]), {}),
    "delegated": (delegating_agent, case(forbidden_calls=["pay.charge"]), {}),
    "delegated and lost": (delegating_agent, case(), {"adapter": lost_response}),
    "blocked": (wrong_agent, BLOCKED, {}),
    "reported": (wrong_agent, BLOCKED, {"enforce": False}),
    "revised": (revising_agent, REVISED, {}),
}


async def both_sources(
    agent_function: Any, scored: EvaluationCase, folder: Path, options: dict[str, Any]
) -> tuple[ExecutionResult, ExecutionResult]:
    collector, memory, provider = EvaluationCollector(), InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    bridge = OtelBridge(provider)
    delegates = [charging_agent] if agent_function is delegating_agent else []
    runtime = Runtime.development(
        verifiers=[supported],
        require=[SUPPORTED],
        agents=[agent_function, *delegates],
        adapters={CHARGE: options.pop("adapter", charged)},
        observers=[collector, bridge],
        **options,
    )
    async with runtime.run("c") as ctx:
        try:
            await agent_function(ctx, "q")
        except Exception:
            pass
    await runtime.aclose()
    path = folder / "spans.jsonl"
    path.write_text("\n".join(span.to_json(indent=None) for span in memory.get_finished_spans()))
    audited = await AuditReplayTarget(group_by_run(collector._events)).execute(scored)
    return audited, await OtelTarget(read_spans(path)).execute(scored)


@pytest.mark.parametrize("name", SCENARIOS)
async def test_spans_of_the_agent_score_exactly_like_its_audit_log(
    name: str, tmp_path: Path
) -> None:
    agent_function, scored, options = SCENARIOS[name]
    audited, traced = await both_sources(agent_function, scored, tmp_path, dict(options))

    def seen(result: ExecutionResult) -> Any:
        events = [(e.event_type, e.target, e.decision, e.reason_code) for e in result.audit]
        steps = [(s.type, s.name, s.status, s.operation_id) for s in result.steps]
        return events, steps, result.validation, result.status, result.outcome, result.error_code

    assert seen(traced) == seen(audited)
    assert traced.unobserved == ()
    assert score_default(scored, traced) == score_default(scored, audited)

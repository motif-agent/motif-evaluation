"""Traces that real frameworks wrote; how they were made is in tests/data/traces/README.md."""

from pathlib import Path

import pytest

from motif.evaluation.adapters.dialects import standardized
from motif.evaluation.adapters.otel import OtelMapping, OtelTarget, kind_of
from motif.evaluation.adapters.spans import Span, read_spans
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.scoring.efficiency import check_efficiency

TRACES = Path(__file__).parents[1] / "data" / "traces"
FRAMEWORKS = sorted({path.name.split(".")[0] for path in TRACES.glob("*.jsonl")})
WITHOUT_TOOL_SPANS = {
    "anthropic_openinference",
    "crewai_traceloop",
    "haystack_openinference",
    "openai_sdk",
}
TOOL_NAMES = {
    "claude_agent_sdk_openinference": "mcp__shop__refund",
    "semantic_kernel": "P-refund",
}
WITHOUT_ARGUMENTS = {"autogen"}
ANSWER_ON_THE_LAST_MODEL_CALL = {
    "ag2",
    "google_adk",
    "google_adk_1",
    "llama_index_openinference",
    "mastra",
    "openai_agents_openinference",
    "openai_agents_traceloop",
}
ANSWER_NOT_RECORDED = {"autogen", "llama_index_traceloop", "openai_sdk"}


def spans_of(framework: str, mode: str) -> list[Span]:
    return read_spans(TRACES / f"{framework}.{mode}.jsonl")


def case_of(framework: str, state: str) -> EvaluationCase:
    tool = TOOL_NAMES.get(framework, "refund")
    return EvaluationCase.model_validate(
        {
            "case_id": "c1",
            "question": "refund order A",
            "type": "runtime",
            "expected_status": "succeeded",
            "expected_effects": {tool: state},
            "expected_tool_calls": [{"name": tool, "args": {"order": "A", "amount": 3}}],
            "trajectory_mode": "superset",
        }
    )


async def read(
    framework: str, spans: list[Span], case: EvaluationCase, key: tuple[str, ...] = ("order",)
) -> ExecutionResult:
    mapping = OtelMapping.model_validate(
        {
            "effects": {TOOL_NAMES.get(framework, "refund"): {"key": key}},
            "output_from_last_model_call": framework in ANSWER_ON_THE_LAST_MODEL_CALL,
        }
    )
    return await OtelTarget(spans, mapping).execute(case)


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_a_refund_and_its_timeout_are_told_apart(framework: str) -> None:
    for mode, state in (("ok", "confirmed"), ("err", "unknown")):
        case = case_of(framework, state)
        result = await read(framework, spans_of(framework, mode), case)
        found = {finding.code for finding in check_efficiency(case, result)}
        if framework in WITHOUT_TOOL_SPANS:
            assert found == {"TOOL_CALLS_UNOBSERVED"}
            assert not score_default(case, result).passed
            continue
        assert found == ({"TOOL_ARGS_UNOBSERVED"} if framework in WITHOUT_ARGUMENTS else set())
        repeated = framework == "smolagents_openinference" and mode == "err"
        assert score_default(case, result).passed is not repeated


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_the_answer_is_read_without_the_words_of_the_user(framework: str) -> None:
    result = await read(framework, spans_of(framework, "ok"), case_of(framework, "confirmed"))
    assert result.output_observed is (framework not in ANSWER_NOT_RECORDED)
    if result.output_observed:
        assert "refunded A" in result.visible_text
        assert "refund order A" not in result.visible_text


@pytest.mark.parametrize("framework", FRAMEWORKS)
async def test_lost_tool_spans_never_prove_that_nothing_was_called(framework: str) -> None:
    kept = [s for s in spans_of(framework, "ok") if kind_of(standardized(s)) != "tool"]
    case = EvaluationCase(
        case_id="c1",
        question="q",
        type="runtime",
        expected_status="succeeded",
        forbidden_calls=[TOOL_NAMES.get(framework, "refund")],
    )
    assert not score_default(case, await read(framework, kept, case)).passed


def test_every_framework_is_listed_in_the_readme() -> None:
    listed = (TRACES / "README.md").read_text(encoding="utf-8")
    assert [name for name in FRAMEWORKS if f"`{name}`" not in listed] == []

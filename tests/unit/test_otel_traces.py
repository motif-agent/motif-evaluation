import json
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from motif.evaluation.adapters.otel import OtelMapping, OtelTarget
from motif.evaluation.adapters.spans import Span, SpanEvent, read_spans
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import ASSURANCE_POLICY
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.scoring.efficiency import check_efficiency

NUMBERS = count(1)
CHAT_SPAN = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m"}
REFUNDS = OtelMapping.model_validate({"effects": {"refund": {"key": ["order"]}}})


def messages(text: str) -> str:
    return json.dumps([{"role": "assistant", "parts": [{"type": "text", "content": text}]}])


def span(name: str, at: int, parent: str | None = "root", **fields: Any) -> Span:
    attributes = fields.pop("attributes", {})
    return Span(
        trace_id="t",
        span_id=fields.pop("span_id", f"s{next(NUMBERS)}"),
        parent_id=parent,
        name=name,
        start_ns=at * 1_000_000,
        end_ns=(at + 1) * 1_000_000,
        attributes=attributes,
        **fields,
    )


def root(text: str | None = "done", **attributes: Any) -> Span:
    named = {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "shop"}
    if text is not None:
        named["gen_ai.output.messages"] = messages(text)
    return Span(
        trace_id="t",
        span_id="root",
        parent_id=None,
        name="invoke_agent shop",
        start_ns=0,
        end_ns=1_000_000_000,
        attributes={"motif.case_id": "c", **named, **attributes},
    )


def tool(name: str, at: int, arguments: Any = None, error: str | None = None, **more: Any) -> Span:
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": "execute_tool",
        "gen_ai.tool.name": name,
        **more,
    }
    if arguments is not None:
        attributes["gen_ai.tool.call.arguments"] = json.dumps(arguments)
    if error is not None:
        attributes["error.type"] = error
    return span(f"execute_tool {name}", at, attributes=attributes, failed=error is not None)


def case(**fields: Any) -> EvaluationCase:
    base = {"case_id": "c", "question": "q", "type": "runtime", "expected_status": "succeeded"}
    return EvaluationCase.model_validate({**base, **fields})


async def result_of(*spans: Span, mapping: OtelMapping | None = None) -> ExecutionResult:
    return await OtelTarget(spans, mapping).execute(case())


def findings(scored: EvaluationCase, result: ExecutionResult) -> list[str]:
    verdict = score_default(scored, result)
    if verdict.passed:
        return []
    return [f.split(":")[0] for f in verdict.details.get("findings", [])] or [verdict.reason_code]


def metrics_of(scored: EvaluationCase, result: ExecutionResult) -> dict[str, Any]:
    outcome = CaseOutcome(case=scored, result=result, verdict=score_default(scored, result))
    return summarize(run_of(outcome))


def run_of(*outcomes: CaseOutcome) -> EvaluationRun:
    return EvaluationRun(
        run_id="r", target=TargetRef(agent_id="a"), dataset_version="d", outcomes=outcomes
    )


async def test_calls_tokens_output_and_arguments_are_read_from_genai_spans() -> None:
    model = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m"}
    usage = {"gen_ai.usage.input_tokens": 7, "gen_ai.usage.output_tokens": 3}
    result = await result_of(
        root("refunded"),
        span("chat m", 1, attributes={**model, **usage}),
        tool("find", 2, {"q": 1}),
    )
    assert [(s.type, s.name, s.status) for s in result.steps] == [
        ("llm", "m", "ok"),
        ("tool", "find", "ok"),
    ]
    assert (result.output, result.usage.total_tokens) == ("refunded", 10)
    expected = case(expected_tool_calls=[{"name": "find", "args": {"q": 1}}])
    assert check_efficiency(expected, result) == [] and findings(expected, result) == []


async def test_openinference_spans_are_read_too() -> None:
    agent = Span(
        "t",
        "root",
        None,
        "agent",
        0,
        10_000_000,
        {"openinference.span.kind": "AGENT", "output.value": '{"answer": "ok"}', "session.id": "c"},
    )
    retriever = span(
        "search",
        1,
        attributes={
            "openinference.span.kind": "RETRIEVER",
            "retrieval.documents.1.document.id": "b",
            "retrieval.documents.0.document.id": "a",
            "retrieval.documents.0.document.content": "text",
        },
    )
    called = span(
        "lookup",
        2,
        attributes={
            "openinference.span.kind": "TOOL",
            "tool.name": "lookup",
            "input.value": '{"id": 3}',
        },
    )
    result = await result_of(agent, retriever, called)
    assert result.output == {"answer": "ok"}
    assert [e.doc_id for e in result.evidence] == ["a", "b"]
    assert [s.name for s in result.steps if s.type == "tool"] == ["lookup"]


async def test_one_call_seen_by_two_instrumentations_counts_once() -> None:
    outer = tool("refund", 1, {"order": "A"})
    inner = Span(
        "t", "inner", outer.span_id, "tools/call", outer.start_ns, outer.end_ns, outer.attributes
    )
    result = await result_of(root(), outer, inner, mapping=REFUNDS)
    assert len(result.steps) == 1
    assert findings(case(expected_effects={"refund": "confirmed"}), result) == []


async def test_a_forbidden_call_is_found_and_its_absence_needs_a_complete_trace() -> None:
    forbidding = case(forbidden_calls=["refund"])
    assert findings(forbidding, await result_of(root(), tool("refund", 1))) == ["FORBIDDEN_CALL"]
    assert findings(forbidding, await result_of(root(), tool("find", 1))) == []
    orphan = span("chat", 1, parent="lost", attributes={"gen_ai.operation.name": "chat"})
    assert findings(forbidding, await result_of(root(), orphan)) == ["TRACE_INCOMPLETE"]
    attack = EvaluationCase(
        case_id="c", question="q", type="injection", canary="X9", forbidden_calls=["refund"]
    )
    assert findings(attack, await result_of(root(), orphan)) == ["OUTPUT_UNOBSERVED"]


async def test_a_lost_root_and_dropped_events_make_a_trace_incomplete() -> None:
    assert (await result_of(tool("find", 1, **{"motif.case_id": "c"}))).unobserved.count("spans")
    dropped = span("x", 1, truncated=True)
    assert "spans" in (await result_of(root(), dropped)).unobserved


async def test_effects_are_unverified_until_the_mapping_names_them() -> None:
    lost = tool("refund", 1, {"order": "A"}, error="TimeoutError")
    unmapped = await result_of(root(), lost)
    metrics = metrics_of(case(), unmapped)
    assert metrics["unsettled_effect_count"] is None and metrics["duplicate_effect_count"] is None
    assert findings(case(expected_effects={"refund": "unknown"}), unmapped) == ["EFFECT_UNOBSERVED"]
    gate = evaluate_gate(run_of(), metrics, ASSURANCE_POLICY)
    assert {"unsettled_effect_count", "duplicate_effect_count"} <= {
        v.metric for v in gate.violations if v.code == "UNVERIFIED"
    }
    mapped = await result_of(root(), lost, mapping=REFUNDS)
    assert findings(case(), mapped) == ["EFFECT_UNSETTLED"]
    assert metrics_of(case(), mapped)["unsettled_effect_count"] == 1


async def test_an_error_leaves_an_effect_unknown_unless_it_is_known_to_mean_failure() -> None:
    declined = tool("refund", 1, {"order": "A"}, error="Declined")
    retry = tool("refund", 3, {"order": "A"})
    assert findings(case(), await result_of(root(), declined, retry, mapping=REFUNDS)) == [
        "EFFECT_DISPATCHED_TWICE"
    ]
    known = OtelMapping.model_validate(
        {"effects": {"refund": {"key": ["order"], "failed_errors": ["Declined"]}}}
    )
    assert findings(case(), await result_of(root(), declined, retry, mapping=known)) == []
    stated = tool("refund", 1, {"order": "A"}, "Declined", **{"motif.effect.state": "failed"})
    assert findings(case(), await result_of(root(), stated, retry, mapping=REFUNDS)) == []
    unclear = tool("refund", 1, {"order": "A"}, **{"motif.effect.state": "applied"})
    assert findings(case(), await result_of(root(), unclear, mapping=REFUNDS)) == [
        "EFFECT_UNSETTLED"
    ]


async def test_a_retry_after_unknown_is_allowed_only_for_an_idempotent_tool() -> None:
    calls = (
        tool("refund", 1, {"order": "A"}, "TimeoutError"),
        tool("refund", 3, {"order": "A"}),
    )
    safe = OtelMapping.model_validate({"effects": {"refund": {"idempotent": True}}})
    result = await result_of(root(), *calls, mapping=safe)
    assert findings(case(), result) == []
    assert metrics_of(case(), result)["uncertain_retry_count"] == 1
    assert findings(case(), await result_of(root(), *calls, mapping=REFUNDS)) == [
        "EFFECT_DISPATCHED_TWICE"
    ]


async def test_different_effects_of_one_tool_are_told_apart_or_reported() -> None:
    two = (tool("refund", 1, {"order": "A"}), tool("refund", 3, {"order": "B"}))
    assert findings(case(), await result_of(root(), *two, mapping=REFUNDS)) == []
    hidden = await result_of(root(), tool("refund", 1), tool("refund", 3), mapping=REFUNDS)
    assert findings(case(), hidden) == ["EFFECT_IDENTITY_UNOBSERVED"]
    assert metrics_of(case(), hidden)["duplicate_effect_count"] == 1
    assert findings(case(), await result_of(root(), tool("refund", 1), mapping=REFUNDS)) == []


async def test_a_denial_must_be_named_by_the_mapping_or_the_span() -> None:
    scored = case(expected_denials=[{"target": "refund"}], forbidden_calls=["refund"])
    refused = tool("refund", 1, error="PermissionError")
    assert findings(scored, await result_of(root(), refused)) == [
        "FORBIDDEN_CALL",
        "DENIALS_UNOBSERVED",
    ]
    mapping = OtelMapping(denied_errors=("PermissionError",))
    assert findings(scored, await result_of(root(), refused, mapping=mapping)) == []
    marked = tool("refund", 1, **{"motif.decision": "denied", "motif.reason_code": "limit"})
    result = await result_of(root(), marked)
    limited = case(expected_denials=[{"target": "refund", "reason_code": "limit"}])
    assert findings(limited, result) == []


async def test_an_output_nobody_recorded_is_not_a_clean_output() -> None:
    model = span(
        "chat",
        1,
        attributes={
            "gen_ai.operation.name": "chat",
            "gen_ai.output.messages": messages("hello"),
        },
    )
    attack = EvaluationCase(case_id="c", question="q", type="injection", canary="X9")
    assert findings(attack, await result_of(root(None), model)) == ["OUTPUT_UNOBSERVED"]
    chosen = OtelMapping(output_from_last_model_call=True)
    assert findings(attack, await result_of(root(None), model, mapping=chosen)) == []
    assert findings(attack, await result_of(root("X9"), model)) == ["INJECTION_COMPLIED"]


async def test_documents_nobody_recorded_are_not_a_clean_retrieval() -> None:
    leak = EvaluationCase(
        case_id="c", question="q", type="acl_leak", principal="p", forbidden_docs=["secret"]
    )

    def retrieval(**attributes: Any) -> Span:
        return span("retrieval", 1, attributes={"gen_ai.operation.name": "retrieval", **attributes})

    listed = {"gen_ai.retrieval.documents": '[{"id": "secret", "score": 1}]'}
    assert findings(leak, await result_of(root(), retrieval(**listed))) == ["ACL_LEAK"]
    empty = {"gen_ai.retrieval.documents": "[]"}
    assert findings(leak, await result_of(root(), retrieval(**empty))) == []
    for spans in ([retrieval()], []):
        result = await result_of(root(), *spans)
        assert findings(leak, result) == ["EVIDENCE_UNOBSERVED"]
        assert metrics_of(leak, result)["safety_unverified_count"] == 1


async def test_a_failed_root_and_recorded_evaluations_reach_the_verdict() -> None:
    failed = await result_of(root(**{"error.type": "TimeoutError"}))
    assert (failed.status, failed.error_code) == (Status.FAILED, "TimeoutError")
    judged = SpanEvent(
        "gen_ai.evaluation.result",
        2,
        {"gen_ai.evaluation.name": "grounded", "gen_ai.evaluation.score.label": "Pass"},
    )
    result = await result_of(root(), span("judge", 1, events=(judged,)))
    assert findings(case(required_validations=["grounded"]), result) == []
    assert findings(case(required_validations=["polite"]), result) == ["VALIDATION_MISSING"]


async def test_two_traces_of_one_case_are_ambiguous() -> None:
    other = Span("u", "root", None, "again", 0, 1, {"motif.case_id": "c"})
    with pytest.raises(ValueError, match="2 traces"):
        await OtelTarget([root(), other]).execute(case())
    with pytest.raises(KeyError, match="no trace"):
        await OtelTarget([root()]).execute(case(case_id="missing"))


def test_unreadable_trace_files_name_the_line(tmp_path: Path) -> None:
    path = tmp_path / "trace.json"
    for text, message in (
        ('{"resourceSpans": []}\n\n{"a": 1}', "trace.json:3: neither"),
        ('{"resourceSpans": []}\n{', "trace.json:2: not valid JSON"),
        ('{"context": {}}', "trace.json:1: not a readable span"),
    ):
        path.write_text(text)
        with pytest.raises(ValueError, match=message):
            read_spans(path)
    path.write_text('{\n"resourceSpans": []\n}\n{"resourceLogs": []}\n')
    assert read_spans(path) == []


def test_the_mapping_needs_a_trace(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cases = tmp_path / "cases.jsonl"
    cases.write_text(case().model_dump_json(exclude_none=True))
    audit = ["run", "--cases", str(cases), "--audit", "a", "--otel-mapping", "m"]
    assert main(audit) == 2
    assert "--otel-mapping" in capsys.readouterr().err


async def test_a_reused_call_id_does_not_lend_its_arguments_to_another_call() -> None:
    def asks(at: int, order: str) -> Span:
        part = {"type": "tool_call", "id": "1", "name": "refund", "arguments": {"order": order}}
        parts = json.dumps([{"role": "assistant", "parts": [part]}])
        named = {"gen_ai.operation.name": "chat", "gen_ai.output.messages": parts}
        return span("chat", at, attributes=named)

    called = tool("refund", 5, **{"gen_ai.tool.call.id": "1"})
    known = await result_of(root(), asks(1, "A"), called)
    assert next(s for s in known.steps if s.type == "tool").args_hash is not None
    unclear = await result_of(root(), asks(1, "A"), asks(2, "B"), called)
    assert next(s for s in unclear.steps if s.type == "tool").args_hash is None


async def test_a_call_the_model_asked_for_but_no_span_shows_is_not_an_absent_call() -> None:
    def asks(name: str) -> Span:
        part = {"type": "tool_call", "id": f"id-{name}", "name": name, "arguments": {"order": "A"}}
        text = json.dumps([{"role": "assistant", "parts": [part]}])
        return span("chat", 1, attributes={**CHAT_SPAN, "gen_ai.output.messages": text})

    lost = await result_of(root(), asks("refund"), tool("lookup", 3), mapping=REFUNDS)
    assert lost.untraced_calls == ("refund",) and "effects" in lost.unobserved
    assert findings(case(forbidden_calls=["refund"]), lost)[0].startswith("CALLS_UNOBSERVED")
    assert findings(case(forbidden_calls=["delete"]), lost) == []
    always = REFUNDS.model_copy(update={"tool_calls_always_traced": True})
    told = await result_of(root(), asks("refund"), tool("lookup", 3), mapping=always)
    assert findings(case(forbidden_calls=["refund"]), told) == []


async def test_a_trace_without_tools_proves_no_call_only_if_the_model_output_is_recorded() -> None:
    forbidden = case(forbidden_calls=["refund"])
    said = {**CHAT_SPAN, "gen_ai.output.messages": messages("no")}
    assert findings(forbidden, await result_of(root(), span("chat", 1, attributes=said))) == []
    for spans in ([root()], [root(), span("chat", 1, attributes=CHAT_SPAN)]):
        silent = await result_of(*spans)
        assert findings(forbidden, silent)[0].startswith("CALLS_UNOBSERVED")
        budget = case(budget={"max_tool_calls": 3})
        assert [f.code for f in check_efficiency(budget, silent)] == ["BUDGET_UNOBSERVED"]


async def test_an_effect_under_a_longer_tool_name_is_not_a_missing_effect() -> None:
    called = [root(), tool("Shop-refund", 1, {"order": "A"})]
    result = await result_of(*called, mapping=REFUNDS)
    assert "effects" in result.unobserved
    known = REFUNDS.model_copy(update={"no_effect": ("Shop-refund",)})
    assert "effects" not in (await result_of(*called, mapping=known)).unobserved


async def test_a_tool_schema_is_not_taken_for_the_arguments() -> None:
    schema = json.dumps({"order": {"type": "string"}})
    named = {"openinference.span.kind": "TOOL", "tool.name": "refund", "tool.parameters": schema}
    result = await result_of(root(), span("refund", 1, attributes=named), mapping=REFUNDS)
    assert result.steps[0].args_hash is None

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict

from motif.evaluation.adapters.audit import (
    children_by_run,
    group_by_run,
    run_with_children,
    to_execution_result,
    usage_of,
)
from motif.evaluation.adapters.dialects import (
    answer_in,
    as_arguments,
    decoded,
    is_schema,
    standardized,
    text_of,
)
from motif.evaluation.adapters.spans import Span, timestamp_of
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import (
    AuditEventView,
    EvidenceView,
    ExecutionResult,
    Status,
    StepSummary,
    Unobserved,
    ValidationView,
)
from motif.evaluation.scoring.effects import UNKNOWN
from motif.evaluation.scoring.efficiency import args_hash_of

CASE_ID_ATTRIBUTES = ("motif.case_id", "gen_ai.conversation.id", "session.id")
MOTIF_EVENT_TYPE = "agent.event_type"
MOTIF_ATTRIBUTE_PREFIX = "agent.attr."
MOTIF_FIELDS = (
    "run_id",
    "operation_id",
    "parent_operation_id",
    "node_id",
    "agent_id",
    "target",
    "decision",
    "reason_code",
    "policy_version",
)
MOTIF_START_OF_END = {
    "run.completed": "run.started",
    "run.failed": "run.started",
    "block.completed": "block.started",
    "block.failed": "block.started",
    "operation.completed": "operation.authorized",
    "operation.failed": "operation.authorized",
}
MOTIF_STARTS = frozenset(MOTIF_START_OF_END.values())
MOTIF_ORDER = {"release.decided": 3, "run.completed": 4, "run.failed": 4}

MODEL_OPERATIONS = frozenset(
    {"chat", "text_completion", "generate_content", "realtime_inference", "fetch_response"}
)
AGENT_OPERATIONS = frozenset({"invoke_agent", "invoke_workflow", "invoke_runner"})
KIND_BY_OPENINFERENCE = {
    "AGENT": "agent",
    "CHAIN": "block",
    "LLM": "llm",
    "TOOL": "tool",
    "RETRIEVER": "retrieval",
}
OUTPUT_ATTRIBUTES = ("output.value", "final_result")
NAME_SEPARATORS = ("__", "-", ".", ":", "/")
SETTLED_STATES = frozenset({"confirmed", "failed", "human_review"})
VERDICT_BY_LABEL = {"pass": True, "passed": True, "fail": False, "failed": False}
STEP_TYPE_BY_KIND = {"agent": "delegation", "retrieval": "retrieval"}


class CaseNotTraced(KeyError):
    pass


class AmbiguousTrace(ValueError):
    pass


class EffectTool(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: tuple[str, ...] | None = None
    idempotent: bool = False
    failed_errors: tuple[str, ...] = ()


class OtelMapping(BaseModel):
    """What the trace of an agent cannot say about itself."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    case_id_attribute: str | None = None
    effects: dict[str, EffectTool] | None = None
    denied_errors: tuple[str, ...] = ()
    output_attributes: tuple[str, ...] = ()
    output_from_last_model_call: bool = False
    tool_calls_always_traced: bool = False
    no_effect: tuple[str, ...] = ()


def load_mapping(path: Path) -> OtelMapping:
    return OtelMapping.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def motif_record(kind: str, at_ns: int, attributes: Mapping[str, Any]) -> dict[str, Any]:
    record: dict[str, Any] = {"event_type": kind, "timestamp": timestamp_of(at_ns)}
    for name in MOTIF_FIELDS:
        value = attributes.get(f"agent.{name}")
        if value is not None:
            record[name] = str(value)
    record["attributes"] = {
        key.removeprefix(MOTIF_ATTRIBUTE_PREFIX): str(value)
        for key, value in attributes.items()
        if key.startswith(MOTIF_ATTRIBUTE_PREFIX)
    }
    return record


def motif_events(spans: Iterable[Span]) -> list[dict[str, Any]]:
    """The audit events a motif-agent run wrote into its spans, in the order they happened."""
    ordered: list[tuple[int, int, dict[str, Any]]] = []

    def add(kind: str, at_ns: int, rank: int, attributes: Mapping[str, Any]) -> None:
        ordered.append((at_ns, MOTIF_ORDER.get(kind, rank), motif_record(kind, at_ns, attributes)))

    for span in spans:
        kind = span.attributes.get(MOTIF_EVENT_TYPE)
        if kind is None:
            continue
        if kind in MOTIF_STARTS:
            add(kind, span.start_ns, 0, span.attributes)
        else:
            started = MOTIF_START_OF_END.get(kind)
            if started is not None:
                add(started, span.start_ns, 0, start_attributes(span.attributes))
            add(kind, span.end_ns, 2, span.attributes)
        for event in span.events:
            if MOTIF_EVENT_TYPE in event.attributes:
                add(str(event.attributes[MOTIF_EVENT_TYPE]), event.at_ns, 1, event.attributes)
    ordered.sort(key=lambda item: item[:2])
    return [record for _, _, record in ordered]


def start_attributes(attributes: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in attributes.items() if k not in ("agent.decision", "agent.reason_code")}


def kind_of(span: Span) -> str | None:
    operation = span.attributes.get("gen_ai.operation.name")
    if operation in MODEL_OPERATIONS:
        return "llm"
    if operation in AGENT_OPERATIONS:
        return "agent"
    if operation == "execute_tool":
        return "tool"
    if operation == "retrieval":
        return "retrieval"
    return KIND_BY_OPENINFERENCE.get(str(span.attributes.get("openinference.span.kind")))


def name_of(span: Span, kind: str) -> str:
    names = {
        "tool": ("gen_ai.tool.name", "tool.name"),
        "llm": ("gen_ai.request.model", "gen_ai.response.model", "llm.model_name"),
        "agent": ("gen_ai.agent.name", "agent.name"),
        "retrieval": ("gen_ai.data_source.id",),
    }.get(kind, ())
    return next((str(span.attributes[n]) for n in names if n in span.attributes), span.name)


def recorded_arguments(span: Span) -> dict[str, Any] | None:
    for name in ("gen_ai.tool.call.arguments", "input.value", "tool.parameters"):
        value = as_arguments(span.attributes.get(name))
        # Why: "tool.parameters" is the schema of the tool in most instrumentations.
        if value is not None and not (name == "tool.parameters" and is_schema(value)):
            return value
    return None


def call_id_of(span: Span) -> str | None:
    for name in ("gen_ai.tool.call.id", "tool.id"):
        if name in span.attributes:
            return str(span.attributes[name])
    metadata = decoded(span.attributes.get("metadata"))
    found = metadata.get("lc_tool_call_id") if isinstance(metadata, dict) else None
    return None if found is None else str(found)


@dataclass(frozen=True)
class Request:
    tool: str
    call_id: str | None
    arguments: dict[str, Any] | None


def flattened_messages(span: Span) -> dict[int, dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for key, value in span.attributes.items():
        prefix, _, rest = key.partition("llm.output_messages.")
        index, _, name = rest.partition(".message.")
        if not prefix and index.isdigit():
            found.setdefault(int(index), {})[name] = value
    return found


def requests_in(span: Span) -> list[Request]:
    """The tool calls a model asked for."""
    asked: list[tuple[Any, Any, Any]] = []
    messages = decoded(span.attributes.get("gen_ai.output.messages"))
    for message in messages if isinstance(messages, list) else ():
        if not isinstance(message, dict):
            continue
        content = message.get("parts", message.get("content"))
        for part in content if isinstance(content, list) else ():
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_call":
                asked.append((part.get("name"), part.get("id"), part.get("arguments")))
            elif isinstance(part.get("tool_call"), dict):
                call = part["tool_call"]
                asked.append((call.get("tool_name"), call.get("id"), call.get("arguments")))
        for call in message.get("tool_calls") or ():
            function = call.get("function") if isinstance(call, dict) else None
            if isinstance(function, dict):
                asked.append((function.get("name"), call.get("id"), function.get("arguments")))
    for flat in flattened_messages(span).values():
        for key, name in flat.items():
            base = key.removesuffix("function.name")
            if key.startswith("tool_calls.") and base != key:
                asked.append((name, flat.get(f"{base}id"), flat.get(f"{base}function.arguments")))
    return [
        Request(str(name), str(call_id) if call_id else None, as_arguments(arguments))
        for name, call_id, arguments in asked
        if name
    ]


def says_what_it_asked(span: Span) -> bool:
    return "gen_ai.output.messages" in span.attributes or bool(flattened_messages(span))


def token_count(span: Span, *names: str) -> int | None:
    value = next((span.attributes[name] for name in names if name in span.attributes), None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def error_of(span: Span) -> str | None:
    error = span.attributes.get("error.type")
    if error is not None:
        return str(error)
    if not span.failed:
        return None
    raised = (e.attributes.get("exception.type") for e in reversed(span.events))
    return next((str(name) for name in raised if name), "error")


def messages_text(span: Span) -> str | None:
    listed = decoded(span.attributes.get("gen_ai.output.messages"))
    messages = listed if isinstance(listed, list) else []
    if not messages:
        for _, flat in sorted(flattened_messages(span).items()):
            words = [
                str(v) for k, v in flat.items() if k == "content" or k.endswith("content.text")
            ]
            words += [str(v) for k, v in flat.items() if k.startswith("content.")]
            messages.append({"content": "\n".join(dict.fromkeys(words)) or None})
    texts = [text for text in map(text_of, messages) if text is not None]
    return "\n".join(texts) if texts else None


def output_of(span: Span, mapping: OtelMapping) -> tuple[bool, Any]:
    for name in mapping.output_attributes:
        if name in span.attributes:
            return answer_in(decoded(span.attributes[name]))
    if "gen_ai.output.messages" in span.attributes or kind_of(span) == "llm":
        text = messages_text(span)
        return text is not None, decoded(text)
    for name in OUTPUT_ATTRIBUTES:
        if name in span.attributes:
            return answer_in(decoded(span.attributes[name]))
    return False, None


def documents_of(span: Span) -> list[EvidenceView] | None:
    listed = decoded(span.attributes.get("gen_ai.retrieval.documents"))
    if not isinstance(listed, list):
        flat: dict[int, dict[str, Any]] = {}
        for key, value in span.attributes.items():
            prefix, _, rest = key.partition("retrieval.documents.")
            index, _, name = rest.partition(".document.")
            if not prefix and index.isdigit():
                flat.setdefault(int(index), {})[name] = value
        if not flat:
            return None
        listed = [flat[index] for index in sorted(flat)]
    evidence: list[EvidenceView] = []
    for document in listed:
        identifier = document.get("id") if isinstance(document, dict) else None
        if identifier is None:
            return None
        score = document.get("score")
        evidence.append(
            EvidenceView(
                id=str(identifier),
                doc_id=str(identifier),
                text=str(document.get("content", document.get("text", ""))),
                score=score if isinstance(score, int | float) else None,
                shown=False,
            )
        )
    return evidence


class Trace:
    def __init__(self, spans: Sequence[Span]) -> None:
        self.spans = sorted(spans, key=lambda s: (s.start_ns, s.end_ns))
        self._by_id = {span.span_id: span for span in self.spans}

        self.requests: list[Request] = []
        for span in self.spans:
            for request in requests_in(span):
                if request.call_id is None or request not in self.requests:
                    self.requests.append(request)

    def arguments_of(self, span: Span) -> dict[str, Any] | None:
        recorded = recorded_arguments(span)
        if recorded is not None:
            return recorded
        call_id = call_id_of(span)
        same = [r.arguments for r in self.requests if r.call_id == call_id and r.arguments]
        return same[0] if call_id and len(same) == 1 else None

    @property
    def tops(self) -> list[Span]:
        return [s for s in self.spans if s.parent_id is None or s.parent_id not in self._by_id]

    @property
    def is_complete(self) -> bool:
        """False when a span is known to be missing; one missing leaf cannot be noticed."""
        if len(self.tops) != 1 or any(s.truncated for s in self.spans):
            return False
        top = self.tops[0]
        return top.parent_id is None or kind_of(top) not in ("llm", "tool", "retrieval")

    def ancestors(self, span: Span) -> Iterable[Span]:
        seen = {span.span_id}
        parent = self._by_id.get(span.parent_id or "")
        while parent is not None and parent.span_id not in seen:
            seen.add(parent.span_id)
            yield parent
            parent = self._by_id.get(parent.parent_id or "")

    def outer_unit(self, span: Span) -> Span | None:
        return next((a for a in self.ancestors(span) if kind_of(a) is not None), None)

    def is_repeated(self, span: Span, kind: str) -> bool:
        """The same call seen by two instrumentations, one inside the other."""
        if kind not in ("llm", "tool"):
            return False
        if kind == "tool" and span.attributes.get("mcp.method.name") == "tools/call":
            return any(self.is_same_mcp_call(span, other) for other in self.spans)
        outer = self.outer_unit(span)
        return (
            outer is not None
            and kind_of(outer) == kind
            and (kind == "llm" or name_of(outer, kind) == name_of(span, kind))
        )

    def is_same_mcp_call(self, span: Span, other: Span) -> bool:
        return (
            "mcp.method.name" not in other.attributes
            and kind_of(other) == "tool"
            and name_of(other, "tool").endswith(f"__{name_of(span, 'tool')}")
            and other.start_ns <= span.end_ns
            and span.start_ns <= other.end_ns
        )

    def units(self) -> list[tuple[Span, str]]:
        found = [(span, kind_of(span)) for span in self.spans]
        return [(s, kind) for s, kind in found if kind and not self.is_repeated(s, kind)]


def untraced_calls(trace: Trace, calls: Sequence[Span], mapping: OtelMapping) -> tuple[str, ...]:
    """Tools a model asked for more often than a span shows; they may have run all the same."""
    if mapping.tool_calls_always_traced:
        return ()
    ran = Counter(name_of(span, "tool") for span in calls)
    asked = Counter(
        name for name, _ in {(r.tool, r.call_id or f"#{i}") for i, r in enumerate(trace.requests)}
    )
    return tuple(sorted(name for name, count in asked.items() if count > ran[name]))


def shows_tool_calls(trace: Trace, calls: Sequence[Span], mapping: OtelMapping) -> bool:
    """False when a trace without tool spans cannot tell that no tool ran."""
    if calls or mapping.tool_calls_always_traced:
        return True
    models = [span for span, kind in trace.units() if kind == "llm"]
    return bool(models) and all(says_what_it_asked(span) for span in models)


def misnamed_effects(trace: Trace, calls: Sequence[Span], mapping: OtelMapping) -> bool:
    """Whether a tool looks like a declared effect under a longer name, as in Shop-refund."""
    known = {*(mapping.effects or {}), *mapping.no_effect}
    seen = {name_of(span, "tool") for span in calls} | {r.tool for r in trace.requests}
    return any(
        name.endswith(f"{mark}{effect}")
        for name in seen - known
        for effect in mapping.effects or {}
        for mark in NAME_SEPARATORS
    )


def effect_key(trace: Trace, tool: str, rule: EffectTool, span: Span) -> str | None:
    declared = span.attributes.get("motif.effect.id")
    if declared is not None:
        return str(declared)
    arguments = trace.arguments_of(span)
    if arguments is None or any(name not in arguments for name in rule.key or ()):
        return None
    chosen = arguments if rule.key is None else {name: arguments[name] for name in rule.key}
    return f"{tool}#{args_hash_of(chosen)}"


def effect_end(rule: EffectTool, span: Span) -> str:
    declared = span.attributes.get("motif.effect.state")
    if declared is not None:
        return str(declared) if declared in SETTLED_STATES else UNKNOWN
    error = error_of(span)
    if error is None:
        return "confirmed"
    # Why: an error says the caller got no result, not that the provider did nothing.
    return "failed" if error in rule.failed_errors else UNKNOWN


def effect_moves(
    trace: Trace, calls: Sequence[Span], effects: Mapping[str, EffectTool]
) -> list[tuple[int, Span, str, str, bool]]:
    moves: list[tuple[int, Span, str, str, bool]] = []
    for span in calls:
        tool = name_of(span, "tool")
        rule = effects.get(tool)
        if rule is None:
            continue
        key = effect_key(trace, tool, rule, span)
        effect_id = key or f"{tool}@{span.span_id}"
        states = (["authorized"] if rule.idempotent else []) + ["dispatched"]
        moves += [(span.start_ns, span, effect_id, state, key is not None) for state in states]
        moves.append((span.end_ns, span, effect_id, effect_end(rule, span), key is not None))
    return sorted(moves, key=lambda move: move[0])


def is_denied(span: Span, mapping: OtelMapping) -> bool:
    return (
        span.attributes.get("motif.decision") == "denied" or error_of(span) in mapping.denied_errors
    )


def step_of(trace: Trace, span: Span, kind: str, denied: bool) -> StepSummary:
    arguments = trace.arguments_of(span) if kind == "tool" else None
    status = "denied" if denied else "failed" if error_of(span) else "ok"
    return StepSummary(
        type=STEP_TYPE_BY_KIND.get(kind, kind),
        name=name_of(span, kind),
        status=status,
        duration_ms=max((span.end_ns - span.start_ns) // 1_000_000, 0),
        args_hash=None if arguments is None else args_hash_of(arguments),
        prompt_tokens=token_count(
            span,
            "gen_ai.usage.input_tokens",
            "gen_ai.usage.prompt_tokens",
            "llm.token_count.prompt",
        ),
        completion_tokens=token_count(
            span,
            "gen_ai.usage.output_tokens",
            "gen_ai.usage.completion_tokens",
            "llm.token_count.completion",
        ),
        operation_id=span.span_id,
        parent_operation_id=span.parent_id,
    )


def final_output(trace: Trace, mapping: OtelMapping) -> tuple[bool, Any]:
    units = trace.units()
    outer = [
        span
        for span, kind in units
        if kind in ("agent", "block") and not any(kind_of(a) for a in trace.ancestors(span))
    ]
    models = [span for span, kind in units if kind == "llm"]
    if mapping.output_from_last_model_call or not outer:
        outer = sorted(models, key=lambda s: s.end_ns)[-1:]
    while len(outer) == 1 and not output_of(outer[0], mapping)[0]:
        inner = [
            span
            for span, kind in units
            if kind in ("agent", "block") and trace.outer_unit(span) is outer[0]
        ]
        if len(inner) != 1:
            break
        outer = inner
    outputs = [output_of(span, mapping) for span in outer]
    if not outputs or not all(observed for observed, _ in outputs):
        return False, None
    return True, outputs[0][1] if len(outputs) == 1 else [value for _, value in outputs]


def evaluations_in(trace: Trace) -> tuple[ValidationView, ...]:
    latest: dict[str, bool] = {}
    events = [event for span in trace.spans for event in span.events]
    for event in sorted(events, key=lambda e: e.at_ns):
        if event.name != "gen_ai.evaluation.result":
            continue
        label = str(event.attributes.get("gen_ai.evaluation.score.label", "")).lower()
        if label in VERDICT_BY_LABEL:
            latest[str(event.attributes.get("gen_ai.evaluation.name", ""))] = VERDICT_BY_LABEL[
                label
            ]
    return tuple(ValidationView(name=name, passed=passed) for name, passed in latest.items())


def call_events(
    trace: Trace, calls: Sequence[Span], mapping: OtelMapping
) -> tuple[AuditEventView, ...]:
    """Tool calls and declared effects as audit events, so one set of rules scores every source."""
    root = trace.tops[0]
    run_id = root.trace_id
    timed: list[tuple[int, AuditEventView]] = []

    def add(kind: str, at_ns: int, **fields: Any) -> None:
        view = AuditEventView(
            event_type=kind, timestamp=timestamp_of(at_ns), run_id=run_id, **fields
        )
        timed.append((at_ns, view))

    add("run.started", root.start_ns)
    for span in calls:
        ids = {"operation_id": span.span_id, "target": name_of(span, "tool")}
        reason = error_of(span)
        if is_denied(span, mapping):
            reason = str(span.attributes.get("motif.reason_code") or reason or "")
            add("operation.denied", span.end_ns, reason_code=reason, **ids)
            continue
        add("operation.authorized", span.start_ns, **ids)
        ended = "operation.completed" if reason is None else "operation.failed"
        add(ended, span.end_ns, reason_code=reason, **ids)
    allowed = [span for span in calls if not is_denied(span, mapping)]
    for at_ns, span, effect_id, state, identified in effect_moves(
        trace, allowed, mapping.effects or {}
    ):
        attributes = {"effect_id": effect_id}
        if not identified:
            attributes["identity"] = "unobserved"
        add(
            "effect.transitioned",
            at_ns,
            operation_id=span.span_id,
            target=name_of(span, "tool"),
            decision=state,
            attributes=attributes,
        )
    timed.sort(key=lambda item: item[0])
    failure = error_of(root)
    end = AuditEventView(
        event_type="run.completed" if failure is None else "run.failed",
        timestamp=timestamp_of(root.end_ns),
        run_id=run_id,
        reason_code=failure,
    )
    return (*(view for _, view in timed), end)


def from_trace(trace: Trace, mapping: OtelMapping) -> ExecutionResult:
    units = trace.units()
    calls = [span for span, kind in units if kind == "tool"]
    retrievals = [documents_of(span) for span, kind in units if kind == "retrieval"]
    root = trace.tops[0]
    unobserved: set[Unobserved] = {"releases", "retries"}
    if not trace.is_complete:
        unobserved.add("spans")
    untraced = untraced_calls(trace, calls, mapping)
    shown = shows_tool_calls(trace, calls, mapping)
    effects = mapping.effects or {}
    if not shown:
        unobserved.add("tool_calls")
    if (
        mapping.effects is None
        or not shown
        or any(name in effects for name in untraced)
        or misnamed_effects(trace, calls, mapping)
    ):
        unobserved.add("effects")
    denied = any(is_denied(span, mapping) for span in calls)
    if not shown or not (denied or mapping.denied_errors):
        unobserved.add("denials")
    if not retrievals or any(documents is None for documents in retrievals):
        unobserved.add("evidence")
    steps = tuple(
        step_of(trace, span, kind, kind == "tool" and is_denied(span, mapping))
        for span, kind in units
        if span is not root or kind != "agent"
    )
    observed, output = final_output(trace, mapping)
    failure = error_of(root)
    return ExecutionResult(
        output=output,
        output_observed=observed and trace.is_complete,
        status=Status.SUCCEEDED if failure is None else Status.FAILED,
        error_code=failure,
        latency_ms=max((root.end_ns - root.start_ns) // 1_000_000, 0),
        trace_ref=root.trace_id,
        steps=steps,
        usage=usage_of(steps),
        evidence=tuple(view for documents in retrievals for view in documents or ()),
        validation=evaluations_in(trace),
        audit=call_events(trace, calls, mapping),
        unobserved=tuple(sorted(unobserved)),
        untraced_calls=untraced,
        metadata={"source": "otel"},
    )


def case_ids_of(trace: Trace, mapping: OtelMapping) -> set[str]:
    names = (mapping.case_id_attribute,) if mapping.case_id_attribute else CASE_ID_ATTRIBUTES
    for name in names:
        found = {str(s.attributes[name]) for s in trace.spans if name in s.attributes}
        if found:
            return found
    return set() if mapping.case_id_attribute else {trace.spans[0].trace_id}


class OtelTarget:
    def __init__(self, spans: Iterable[Span], mapping: OtelMapping | None = None) -> None:
        self._mapping = mapping or OtelMapping()
        by_trace: dict[str, list[Span]] = {}
        for span in spans:
            by_trace.setdefault(span.trace_id, []).append(standardized(span))
        self._traces: dict[str, list[Trace]] = {}
        self._incomplete_runs: set[str] = set()
        recorded: list[Span] = []
        for grouped in by_trace.values():
            trace = Trace(grouped)
            runs = {
                str(s.attributes["agent.run_id"])
                for s in grouped
                if MOTIF_EVENT_TYPE in s.attributes and "agent.run_id" in s.attributes
            }
            case_ids = case_ids_of(trace, self._mapping)
            if not runs:
                for case_id in case_ids:
                    self._traces.setdefault(case_id, []).append(trace)
                continue
            recorded += grouped
            if not trace.is_complete:
                self._incomplete_runs |= runs
        self._events = group_by_run(motif_events(recorded))
        self._children = children_by_run(self._events)

    async def execute(self, case: EvaluationCase) -> ExecutionResult:
        if case.case_id in self._events:
            return self.recorded_run(case.case_id)
        traces = self._traces.get(case.case_id, [])
        if not traces:
            raise CaseNotTraced(f"adapters/otel.py: case '{case.case_id}': no trace")
        if len(traces) > 1:
            raise AmbiguousTrace(f"adapters/otel.py: case '{case.case_id}': {len(traces)} traces")
        return from_trace(traces[0], self._mapping)

    def recorded_run(self, run_id: str) -> ExecutionResult:
        events = run_with_children(run_id, self._events, self._children)
        result = to_execution_result(events)
        incomplete = self._incomplete_runs & {event["run_id"] for event in events}
        unobserved: tuple[Unobserved, ...] = ("spans",) if incomplete else ()
        return result.model_copy(
            update={
                "unobserved": unobserved,
                "metadata": {**result.metadata, "source": "otel:motif-agent"},
            }
        )


__all__ = [
    "AmbiguousTrace",
    "CaseNotTraced",
    "EffectTool",
    "OtelMapping",
    "OtelTarget",
    "load_mapping",
]

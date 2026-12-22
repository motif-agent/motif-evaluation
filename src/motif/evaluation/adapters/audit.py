import hashlib
import heapq
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import (
    PASSING_VERIFICATION,
    AuditEventView,
    EvidenceView,
    ExecutionResult,
    ReleaseView,
    Status,
    StepSummary,
    Usage,
    ValidationView,
)
from motif.evaluation.scoring.efficiency import ARGS_HASH_LENGTH, agent_tool_steps, args_hash_of

AUDIT_SCHEMA_VERSION = "1"
MODEL_CALL_PREFIX = "model_call:"
CONTROL_PREFIXES = ("permission:", "agent:", "delegate:")
RUN_UNFINISHED = "RUN_UNFINISHED"
UNFINISHED = "unfinished"
STATUS_BY_RELEASE_DECISION = {
    "release": Status.SUCCEEDED,
    "abstain": Status.PARTIAL,
    "revise": Status.BLOCKED,
    "block": Status.BLOCKED,
    "human_review": Status.WAITING_APPROVAL,
}
AGENT_UNIT_EVENTS = frozenset({"block.started", "block.completed", "block.failed"})
BLOCK_ENDS = {"block.completed": "ok", "block.failed": "failed"}
OPERATION_ENDS = {"operation.completed": "ok", "operation.failed": "failed"}
VIEW_FIELDS = frozenset(AuditEventView.model_fields)


def event_view(record: Mapping[str, Any]) -> AuditEventView:
    return AuditEventView.model_validate({k: v for k, v in record.items() if k in VIEW_FIELDS})


def instant(view: AuditEventView) -> datetime:
    return datetime.fromisoformat(view.timestamp)


def elapsed_ms(start: AuditEventView, end: AuditEventView) -> int:
    return max(int((instant(end) - instant(start)).total_seconds() * 1000), 0)


def request_hash(request: bytes) -> str:
    try:
        decoded = json.loads(request)
    except ValueError:
        return hashlib.sha256(request).hexdigest()[:ARGS_HASH_LENGTH]
    return args_hash_of(decoded) if isinstance(decoded, dict) else args_hash_of({"value": decoded})


def operation_type(target: str | None) -> str:
    name = target or ""
    if name.startswith(CONTROL_PREFIXES):
        return "control"
    return "llm" if name.startswith(MODEL_CALL_PREFIX) else "tool"


class StepBuilder:
    def __init__(self, requests: Mapping[str, bytes]) -> None:
        self._requests = requests
        self._steps: list[StepSummary] = []
        self._open: dict[tuple[str, str], tuple[int, AuditEventView]] = {}

    def open(self, kind: str, view: AuditEventView, step_type: str, name: str) -> None:
        operation_id = view.operation_id or ""
        request = self._requests.get(operation_id)
        self._open[(kind, operation_id)] = (len(self._steps), view)
        self._steps.append(
            StepSummary(
                type=step_type,
                name=name,
                status=UNFINISHED,
                args_hash=None if request is None else request_hash(request),
                operation_id=view.operation_id,
                parent_operation_id=view.parent_operation_id,
            )
        )

    def close(self, kind: str, view: AuditEventView, status: str, **extra: Any) -> bool:
        opened = self._open.pop((kind, view.operation_id or ""), None)
        if opened is None:
            return False
        index, start = opened
        self._steps[index] = self._steps[index].model_copy(
            update={"status": status, "duration_ms": elapsed_ms(start, view), **extra}
        )
        return True

    def single(
        self, view: AuditEventView, step_type: str, name: str, status: str, **extra: Any
    ) -> None:
        self.open("single", view, step_type, name)
        self.close("single", view, status, **extra)

    def steps(self) -> tuple[StepSummary, ...]:
        return tuple(self._steps)


def codes_in(text: str) -> tuple[str, ...]:
    return tuple(code for code in text.split(",") if code)


def token_counts(response: bytes) -> tuple[int | None, int | None]:
    try:
        decoded = json.loads(response)
    except ValueError:
        return None, None
    usage = decoded.get("usage") if isinstance(decoded, dict) else None
    if not isinstance(usage, dict):
        return None, None

    def count(*names: str) -> int | None:
        for name in names:
            value = usage.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                return value
        return None

    return count("input_tokens", "prompt_tokens"), count("output_tokens", "completion_tokens")


def with_usage(
    steps: tuple[StepSummary, ...], responses: Mapping[str, bytes]
) -> tuple[StepSummary, ...]:
    updated: list[StepSummary] = []
    for step in steps:
        response = responses.get(step.operation_id or "")
        if step.type != "llm" or response is None:
            updated.append(step)
            continue
        prompt, completion = token_counts(response)
        updated.append(
            step.model_copy(update={"prompt_tokens": prompt, "completion_tokens": completion})
        )
    return tuple(updated)


def with_block_outputs(
    steps: tuple[StepSummary, ...], observations: Sequence[Mapping[str, Any]]
) -> tuple[StepSummary, ...]:
    outputs = {
        o.get("operation_id"): o.get("value") for o in observations if o.get("kind") == "block"
    }
    return tuple(
        step.model_copy(update={"output": outputs[step.operation_id], "output_observed": True})
        if step.type == "block" and step.operation_id in outputs
        else step
        for step in steps
    )


def usage_of(steps: tuple[StepSummary, ...]) -> Usage:
    prompt = sum(s.prompt_tokens or 0 for s in steps if s.type == "llm")
    completion = sum(s.completion_tokens or 0 for s in steps if s.type == "llm")
    return Usage(
        prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
    )


def release_of(observations: Sequence[Mapping[str, Any]]) -> ReleaseView | None:
    released = [o for o in observations if o.get("kind") == "release"]
    if not released:
        return None
    last = released[-1]
    return ReleaseView(
        candidate=last.get("value"),
        decision=last.get("decision"),
        reason_code=last.get("reason_code"),
        diagnostic_codes=tuple(last.get("diagnostic_codes") or ()),
    )


def steps_of(
    views: Sequence[AuditEventView], requests: Mapping[str, bytes]
) -> tuple[StepSummary, ...]:
    builder = StepBuilder(requests)
    for view in views:
        kind = view.event_type
        if kind in AGENT_UNIT_EVENTS and view.attributes.get("unit") == "agent":
            continue
        if kind == "block.started":
            if view.attributes.get("unit") == "delegate":
                builder.open("block", view, "delegation", view.attributes.get("delegate", ""))
            else:
                builder.open("block", view, "block", view.node_id or "")
        elif kind in BLOCK_ENDS:
            builder.close("block", view, BLOCK_ENDS[kind])
        elif kind == "operation.authorized":
            builder.open("operation", view, operation_type(view.target), view.target or "")
        elif kind in OPERATION_ENDS:
            if not builder.close("operation", view, OPERATION_ENDS[kind]):
                builder.single(
                    view, operation_type(view.target), view.target or "", OPERATION_ENDS[kind]
                )
        elif kind == "operation.denied":
            if not builder.close("operation", view, "denied"):
                builder.single(view, operation_type(view.target), view.target or "", "denied")
        elif kind == "verification.completed":
            builder.single(
                view,
                "verification",
                view.target or "",
                view.decision or "",
                diagnostic_codes=codes_in(view.attributes.get("diagnostic_codes", "")),
            )
    return builder.steps()


def validations_of(views: Sequence[AuditEventView]) -> tuple[ValidationView, ...]:
    latest: dict[str, dict[str, bool]] = {}
    for index, view in enumerate(views):
        if view.event_type == "verification.completed" and view.target:
            verifier = view.attributes.get("verifier_id") or f"#{index}"
            latest.setdefault(view.target, {})[verifier] = view.decision == PASSING_VERIFICATION
    return tuple(ValidationView(name=name, passed=all(v.values())) for name, v in latest.items())


def documents_in(response: bytes) -> list[Any]:
    try:
        decoded = json.loads(response)
    except ValueError:
        return []
    documents = decoded.get("documents") if isinstance(decoded, dict) else None
    return documents if isinstance(documents, list) else []


def retrieved_evidence(document: Any) -> EvidenceView | None:
    if not isinstance(document, dict):
        return None
    identifier, text, score = document.get("id"), document.get("text"), document.get("score")
    if not isinstance(identifier, str) or not identifier or not isinstance(text, str):
        return None
    return EvidenceView(
        id=identifier,
        kind="retrieval",
        doc_id=identifier,
        text=text,
        score=None if isinstance(score, bool) or not isinstance(score, int | float) else score,
        shown=False,
    )


def evidence_of(
    steps: tuple[StepSummary, ...], responses: Mapping[str, bytes]
) -> tuple[EvidenceView, ...]:
    evidence: list[EvidenceView] = []
    for step in agent_tool_steps(ExecutionResult(steps=steps)):
        response = responses.get(step.operation_id or "")
        if step.status != "ok" or response is None:
            continue
        found = (retrieved_evidence(document) for document in documents_in(response))
        evidence.extend(view for view in found if view is not None)
    return tuple(evidence)


def last_of(views: Sequence[AuditEventView], *kinds: str) -> AuditEventView | None:
    return next((v for v in reversed(views) if v.event_type in kinds), None)


def status_of(
    views: Sequence[AuditEventView], returned: bool
) -> tuple[Status, str | None, str | None]:
    ended = last_of(views, "run.completed", "run.failed")
    release = last_of(views, "release.decided")
    if ended is not None and ended.event_type == "run.failed":
        return Status.FAILED, ended.reason_code, None if release is None else release.decision
    if release is not None:
        decision = release.decision or ""
        status = STATUS_BY_RELEASE_DECISION.get(decision, Status.FAILED)
        reason = None if status is Status.SUCCEEDED else release.reason_code
        return status, reason, decision
    if ended is None and not returned:
        return Status.FAILED, RUN_UNFINISHED, None
    return Status.SUCCEEDED, None, None


def to_execution_result(
    events: Sequence[Mapping[str, Any]],
    *,
    requests: Mapping[str, bytes] | None = None,
    responses: Mapping[str, bytes] | None = None,
    observations: Sequence[Mapping[str, Any]] = (),
    output: Any = None,
    returned: bool = False,
) -> ExecutionResult:
    views = tuple(event_view(record) for record in events)
    own = tuple(view for view in views if view.run_id == views[0].run_id)
    status, error_code, outcome = status_of(own, returned)
    policy = next((v.policy_version for v in reversed(own) if v.policy_version), None)
    steps = with_block_outputs(
        with_usage(steps_of(views, requests or {}), responses or {}), observations
    )
    return ExecutionResult(
        output=output,
        output_observed=returned or output is not None,
        status=status,
        error_code=error_code,
        outcome=outcome,
        latency_ms=elapsed_ms(own[0], own[-1]) if own else None,
        trace_ref=views[0].run_id if views else None,
        steps=steps,
        usage=usage_of(steps),
        release=release_of(
            [o for o in observations if not own or o.get("run_id", own[0].run_id) == own[0].run_id]
        ),
        evidence=evidence_of(steps, responses or {}),
        validation=validations_of(own),
        audit=views,
        metadata={} if policy is None else {"policy_version": policy},
    )


def group_by_run(records: Iterable[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for record in records:
        run_id = record.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("adapters/audit.py: run_id: every audit record needs a run_id")
        schema = record.get("schema_version", AUDIT_SCHEMA_VERSION)
        if schema != AUDIT_SCHEMA_VERSION:
            raise ValueError(f"adapters/audit.py: schema_version: '{schema}' is not supported")
        grouped.setdefault(run_id, []).append(record)
    return grouped


def children_by_run(
    events_by_run: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[str]]:
    children: dict[str, list[str]] = {}
    for run_id, events in events_by_run.items():
        for record in events:
            parent = (record.get("attributes") or {}).get("parent_run")
            if record.get("event_type") == "run.started" and parent:
                children.setdefault(parent, []).append(run_id)
                break
    return children


def run_with_children(
    run_id: str,
    events_by_run: Mapping[str, Sequence[Mapping[str, Any]]],
    children: Mapping[str, Sequence[str]],
) -> list[Mapping[str, Any]]:
    family = [run_id]
    for member in family:
        family += [child for child in children.get(member, ()) if child not in family]
    return list(
        heapq.merge(
            *(events_by_run.get(member, ()) for member in family),
            key=lambda record: datetime.fromisoformat(record["timestamp"]),
        )
    )


class AuditReplayTarget:
    def __init__(self, events_by_run: Mapping[str, Sequence[Mapping[str, Any]]]) -> None:
        self._events_by_run = events_by_run
        self._children = children_by_run(events_by_run)

    async def execute(self, case: EvaluationCase) -> ExecutionResult:
        if not self._events_by_run.get(case.case_id):
            raise KeyError(f"adapters/audit.py: run '{case.case_id}': no audit events recorded")
        return to_execution_result(
            run_with_children(case.case_id, self._events_by_run, self._children)
        )

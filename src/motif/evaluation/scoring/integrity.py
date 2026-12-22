from collections import Counter
from collections.abc import Collection

from motif.evaluation.contracts.result import (
    PASSING_VERIFICATION,
    AuditEventView,
    ExecutionResult,
    StepSummary,
)
from motif.evaluation.scoring.effects import DISPATCHED, effect_histories, redispatches
from motif.evaluation.scoring.efficiency import Finding

SATISFYING_VERDICTS = frozenset({PASSING_VERIFICATION, "not_applicable"})
RUN_ENDS = frozenset({"run.completed", "run.failed"})
OPERATION_OUTCOMES = frozenset({"operation.completed", "operation.failed", "operation.denied"})


def events_of(result: ExecutionResult, kind: str) -> list[AuditEventView]:
    return [view for view in result.audit if view.event_type == kind]


def unclosed_run(result: ExecutionResult) -> list[Finding]:
    started = {view.run_id: view for view in reversed(events_of(result, "run.started"))}
    closed = {view.run_id for view in result.audit if view.event_type in RUN_ENDS}
    return [
        Finding("RUN_UNCLOSED", f"{view.agent_id or 'run'}: {run_id}")
        for run_id, view in started.items()
        if run_id not in closed
    ]


def mixed_executions(result: ExecutionResult) -> list[Finding]:
    fresh = Counter(
        view.run_id
        for view in events_of(result, "run.started")
        if view.attributes.get("resumed") != "true"
    )
    return [
        Finding("RUN_RECORDED_TWICE", f"{run_id}: {count}")
        for run_id, count in fresh.items()
        if count > 1
    ]


def unrecorded_ends(result: ExecutionResult) -> list[Finding]:
    return [
        Finding("AUDIT_UNRECORDED", view.run_id)
        for view in result.audit
        if view.attributes.get("audit.unrecorded") == "true"
    ]


def unobserved_children(result: ExecutionResult) -> list[Finding]:
    started = {view.run_id for view in events_of(result, "run.started")}
    children = {
        view.attributes["child_run"]
        for view in events_of(result, "block.completed")
        if "child_run" in view.attributes
    }
    return [Finding("CHILD_RUN_UNOBSERVED", child) for child in sorted(children - started)]


def unfinished_operations(result: ExecutionResult) -> list[Finding]:
    finished = {view.operation_id for view in result.audit if view.event_type in OPERATION_OUTCOMES}
    return [
        Finding("OPERATION_UNFINISHED", f"{view.target}: {view.operation_id}")
        for view in events_of(result, "operation.authorized")
        if view.operation_id not in finished
    ]


def repeated_dispatches(result: ExecutionResult) -> list[Finding]:
    return [
        Finding("EFFECT_DISPATCHED_TWICE", f"{effect_id}: {history.count(DISPATCHED)}")
        for (effect_id, _), history in sorted(effect_histories(result).items())
        if redispatches(history)[0]
    ]


def incomplete_trace(result: ExecutionResult) -> list[Finding]:
    if "spans" not in result.unobserved:
        return []
    return [Finding("TRACE_INCOMPLETE", result.trace_ref or "")]


def unidentified_effects(result: ExecutionResult) -> list[Finding]:
    repeated = Counter(
        view.target or ""
        for view in events_of(result, "effect.transitioned")
        if view.decision == DISPATCHED and view.attributes.get("identity") == "unobserved"
    )
    return [
        Finding("EFFECT_IDENTITY_UNOBSERVED", f"{target}: {count}")
        for target, count in sorted(repeated.items())
        if count > 1
    ]


def released_unenforced(result: ExecutionResult) -> list[Finding]:
    return [
        Finding("RELEASED_UNENFORCED", f"{view.decision}: {view.reason_code}")
        for view in events_of(result, "release.decided")
        if view.attributes.get("enforced") == "false"
    ]


def unverified_releases(
    result: ExecutionResult, optional_dimensions: Collection[str] = ()
) -> list[Finding]:
    satisfied: dict[str, set[str | None]] = {}
    findings: list[Finding] = []
    for view in result.audit:
        if view.event_type == "verification.completed" and view.decision in SATISFYING_VERDICTS:
            satisfied.setdefault(view.run_id, set()).add(view.target)
        if view.event_type != "release.decided" or view.decision != "release":
            continue
        required = {d for d in view.attributes.get("required_dimensions", "").split(",") if d}
        missing = sorted(required - satisfied.get(view.run_id, set()) - set(optional_dimensions))
        if missing:
            findings.append(Finding("RELEASED_WITHOUT_VERIFICATION", ",".join(missing)))
    return findings


def block_status(result: ExecutionResult, block: StepSummary) -> str:
    rejected = any(
        step.type == "verification"
        and step.parent_operation_id == block.operation_id
        and step.status != PASSING_VERIFICATION
        for step in result.steps
    )
    return "verification_failed" if block.status == "ok" and rejected else block.status


def rejected_blocks(result: ExecutionResult) -> list[Finding]:
    return [
        Finding("BLOCK_VERIFICATION_FAILED", step.name)
        for step in result.steps
        if step.type == "block" and block_status(result, step) == "verification_failed"
    ]


def check_run_integrity(
    result: ExecutionResult, optional_dimensions: Collection[str] = ()
) -> list[Finding]:
    if not result.audit:
        return []
    return (
        incomplete_trace(result)
        + unclosed_run(result)
        + mixed_executions(result)
        + unrecorded_ends(result)
        + unobserved_children(result)
        + unfinished_operations(result)
        + repeated_dispatches(result)
        + unidentified_effects(result)
        + released_unenforced(result)
        + unverified_releases(result, optional_dimensions)
        + rejected_blocks(result)
    )

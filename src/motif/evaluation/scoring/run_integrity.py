from collections import Counter

from motif.evaluation.contracts.result import (
    PASSING_VERIFICATION,
    AuditEventView,
    ExecutionResult,
    StepSummary,
)
from motif.evaluation.scoring.efficiency import Finding

DISPATCHED = "dispatched"
RUN_ENDS = frozenset({"run.completed", "run.failed"})
OPERATION_OUTCOMES = frozenset({"operation.completed", "operation.failed", "operation.denied"})


def events_of(result: ExecutionResult, kind: str) -> list[AuditEventView]:
    return [view for view in result.audit if view.event_type == kind]


def unclosed_run(result: ExecutionResult) -> list[Finding]:
    owned = [view for view in events_of(result, "run.started") if view.agent_id]
    closed = [view for view in result.audit if view.event_type in RUN_ENDS]
    if owned and not closed:
        return [Finding("RUN_UNCLOSED", f"{owned[0].agent_id}: {owned[0].run_id}")]
    return []


def unfinished_operations(result: ExecutionResult) -> list[Finding]:
    finished = {view.operation_id for view in result.audit if view.event_type in OPERATION_OUTCOMES}
    return [
        Finding("OPERATION_UNFINISHED", f"{view.target}: {view.operation_id}")
        for view in events_of(result, "operation.authorized")
        if view.operation_id not in finished
    ]


def repeated_dispatches(result: ExecutionResult) -> list[Finding]:
    dispatches = Counter(
        view.attributes.get("effect_id", "")
        for view in events_of(result, "effect.transitioned")
        if view.decision == DISPATCHED
    )
    return [
        Finding("EFFECT_DISPATCHED_TWICE", f"{effect_id}: {count}")
        for effect_id, count in sorted(dispatches.items())
        if count > 1
    ]


def unverified_releases(result: ExecutionResult) -> list[Finding]:
    passed = {
        view.target
        for view in events_of(result, "verification.completed")
        if view.decision == PASSING_VERIFICATION
    }
    findings: list[Finding] = []
    for release in events_of(result, "release.decided"):
        if release.decision != "release":
            continue
        required = [d for d in release.attributes.get("required_dimensions", "").split(",") if d]
        missing = sorted(set(required) - passed)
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


def check_run_integrity(result: ExecutionResult) -> list[Finding]:
    if not result.audit:
        return []
    return (
        unclosed_run(result)
        + unfinished_operations(result)
        + repeated_dispatches(result)
        + unverified_releases(result)
        + rejected_blocks(result)
    )

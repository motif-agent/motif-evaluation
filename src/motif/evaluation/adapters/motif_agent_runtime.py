import dataclasses
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any

from motif.agent.core.audit import AuditEvent, audit_record
from motif.agent.core.kernel import Adapter, Route
from motif.agent.core.principal import PrincipalContext
from motif.agent.core.release import ReleaseResult
from motif.agent.ext.replay import Recorder, Recording, RecordingLedger, RecordVault
from motif.agent.sdk import current_operation_id
from motif.agent.sdk.nodes import route_text
from motif.agent.sdk.runtime import Context, Runtime

from motif.evaluation.adapters.motif_agent import to_execution_result
from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status

READER = "motif-evaluation"
RECORDING_RETENTION = timedelta(days=1)

AgentFunction = Callable[..., Awaitable[Any]]
Arguments = Callable[[EvaluationCase], Mapping[str, Any]]
BlockArguments = Callable[[BlockCase], Mapping[str, Any]]


def utc_now() -> datetime:
    return datetime.now(UTC)


SCORING_INPUT_KEYS = frozenset({"check_patterns"})


def question_and_input(case: EvaluationCase) -> Mapping[str, Any]:
    passed = {k: v for k, v in case.input.items() if k not in SCORING_INPUT_KEYS}
    return {"question": case.question, **passed}


def plain(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Enum):
        return plain(value.value)
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [plain(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date | datetime | time):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def run_context(
    runtime: Runtime, run_id: str, principal: PrincipalContext | None = None
) -> AbstractAsyncContextManager[Context]:
    if principal is None:
        return runtime.run(run_id)
    return runtime.run(run_id, principal)


def case_arguments(case: BlockCase) -> Mapping[str, Any]:
    return case.arguments


def output_of(returned: Any) -> Any:
    if not isinstance(returned, ReleaseResult):
        return plain(returned)
    if returned.content is None:
        return None
    try:
        return json.loads(returned.content)
    except ValueError:
        return returned.content.decode("utf-8", errors="replace")


def release_diagnostics(returned: Any) -> dict[str, str]:
    if not isinstance(returned, ReleaseResult) or not returned.diagnostics:
        return {}
    return {"release_diagnostics": ",".join(d.code for d in returned.diagnostics)}


def requests_in(recordings: Mapping[str, Recording]) -> dict[str, bytes]:
    return {key: found.request for key, found in recordings.items()}


def responses_in(recordings: Mapping[str, Recording]) -> dict[str, bytes]:
    return {key: found.response for key, found in recordings.items() if found.response is not None}


class EvaluationCollector:
    def __init__(self) -> None:
        self._events: list[dict[str, Any]] = []
        self._observations: list[dict[str, Any]] = []
        self._vault = RecordVault(utc_now, RECORDING_RETENTION, frozenset({READER}))
        self._ledger = RecordingLedger()

    def observe(self, event: AuditEvent) -> None:
        self._events.append(audit_record(event))

    def observe_result(self, observation: Any) -> None:
        self._observations.append(
            {
                "run_id": observation.run_id,
                "kind": str(observation.kind),
                "operation_id": observation.operation_id,
                "node_id": observation.node_id,
                "value": plain(observation.value),
                "decision": observation.decision,
                "reason_code": observation.reason_code,
                "diagnostic_codes": list(observation.diagnostic_codes),
            }
        )

    def observations_of(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return tuple(record for record in self._observations if record["run_id"] == run_id)

    def recorded(self, adapters: Mapping[Route, Adapter]) -> dict[Route, Adapter]:
        return {
            route: Recorder(
                self._vault,
                self._ledger,
                utc_now,
                label=route_text(route),
                call_id=current_operation_id,
            ).wrap(adapter)
            for route, adapter in adapters.items()
        }

    def events_of(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return tuple(record for record in self._events if record["run_id"] == run_id)

    def recordings_of(self, events: tuple[dict[str, Any], ...]) -> dict[str, Recording]:
        recordings: dict[str, Recording] = {}
        for record in events:
            operation_id = record.get("operation_id")
            if operation_id and operation_id not in recordings:
                recording = self._vault.read(READER, operation_id)
                if recording is not None:
                    recordings[operation_id] = recording
        return recordings

    def result_of(
        self, run_id: str, returned: Any = None, *, finished: bool = False
    ) -> ExecutionResult:
        events = self.events_of(run_id)
        recordings = self.recordings_of(events)
        result = to_execution_result(
            events,
            requests=requests_in(recordings),
            responses=responses_in(recordings),
            observations=self.observations_of(run_id),
            output=output_of(returned),
            returned=finished,
        )
        extra = release_diagnostics(returned)
        return (
            result.model_copy(update={"metadata": {**result.metadata, **extra}})
            if extra
            else result
        )


class AgentTarget:
    def __init__(
        self,
        runtime: Runtime,
        agent: AgentFunction,
        collector: EvaluationCollector,
        *,
        arguments: Arguments = question_and_input,
        principals: Mapping[str, PrincipalContext] | None = None,
    ) -> None:
        self._runtime = runtime
        self._agent = agent
        self._collector = collector
        self._arguments = arguments
        self._principals = dict(principals or {})

    def principal_for(self, case: EvaluationCase) -> PrincipalContext | None:
        if case.principal is None:
            return None
        principal = self._principals.get(case.principal)
        if principal is None:
            raise KeyError(
                f"adapters/motif_agent_runtime.py: principal '{case.principal}': "
                "not configured in AgentTarget(principals=...)"
            )
        return principal

    async def execute(self, case: EvaluationCase) -> ExecutionResult:
        run_id = f"{case.case_id}-{uuid.uuid4().hex[:12]}"
        principal = self.principal_for(case)
        try:
            async with run_context(self._runtime, run_id, principal) as context:
                returned = await self._agent(context, **self._arguments(case))
        except Exception as error:
            failed = self._collector.result_of(run_id)
            return failed.model_copy(
                update={"status": Status.FAILED, "error_code": type(error).__name__}
            )
        return self._collector.result_of(run_id, returned, finished=True)


class BlockTarget:
    def __init__(
        self,
        runtime: Runtime,
        block: AgentFunction,
        collector: EvaluationCollector,
        *,
        fixed: Mapping[str, Any] | None = None,
        arguments: BlockArguments = case_arguments,
    ) -> None:
        self._runtime = runtime
        self._block = block
        self._collector = collector
        self._fixed = dict(fixed or {})
        self._arguments = arguments

    async def execute(self, case: BlockCase) -> BlockOutcome:
        run_id = f"{case.case_id}-{uuid.uuid4().hex[:12]}"
        try:
            async with run_context(self._runtime, run_id) as context:
                returned = await self._block(context, **self._fixed, **self._arguments(case))
        except Exception as error:
            failed = self._collector.result_of(run_id)
            return BlockOutcome(case=case, error=type(error).__name__, result=failed)
        result = self._collector.result_of(run_id, returned, finished=True)
        return BlockOutcome(case=case, output=result.output, result=result)

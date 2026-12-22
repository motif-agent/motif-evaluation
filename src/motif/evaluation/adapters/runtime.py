import base64
import binascii
import dataclasses
import json
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any

from motif.agent.blocks.repository.search import Document
from motif.agent.ext.replay.recording import Recorder, Recording, RecordingLedger, RecordVault
from motif.agent.sdk import Runtime
from motif.agent.sdk.agents.nodes import route_text
from motif.agent.sdk.execution.adapters import JsonFunction
from motif.agent.sdk.execution.development import development_adapters

try:
    from motif.agent.kernel.audit import AuditEvent, audit_record
    from motif.agent.kernel.operation import Adapter, Route
    from motif.agent.kernel.principal import PrincipalContext
    from motif.agent.kernel.release import ReleaseResult
    from motif.agent.sdk.audit.emitter import current_operation_id
    from motif.agent.sdk.execution.runs import DEFAULT_PRINCIPAL
except ModuleNotFoundError:  # motif-agent 0.2
    from motif.agent.core.assurance.release import ReleaseResult
    from motif.agent.core.audit import AuditEvent, audit_record
    from motif.agent.core.mediation.kernel import Adapter, Route
    from motif.agent.core.mediation.principal import PrincipalContext
    from motif.agent.sdk import current_operation_id
    from motif.agent.sdk.execution.runtime import DEFAULT_PRINCIPAL

from motif.evaluation.adapters.audit import (
    children_by_run,
    group_by_run,
    run_with_children,
    to_execution_result,
)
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


def case_arguments(case: BlockCase) -> Mapping[str, Any]:
    return case.arguments


Converter = Callable[[Any], Any]


def converted_arguments(
    converters: Mapping[str, Converter], base: BlockArguments = case_arguments
) -> BlockArguments:
    def arguments(case: BlockCase) -> Mapping[str, Any]:
        given = dict(base(case))
        for name, convert in converters.items():
            if name in given:
                given[name] = convert(given[name])
        return given

    return arguments


def documents_of(value: Any) -> tuple[Document, ...]:
    if not isinstance(value, list):
        raise ValueError("adapters/runtime.py: documents: must be a list")
    documents: list[Document] = []
    for item in value:
        if not isinstance(item, Mapping) or not {"id", "text"} <= set(item):
            raise ValueError("adapters/runtime.py: documents: each item needs 'id' and 'text'")
        documents.append(
            Document(
                id=item["id"],
                text=item["text"],
                score=item.get("score"),
                metadata=dict(item.get("metadata") or {}),
            )
        )
    return tuple(documents)


def decoded_base64(value: Any) -> bytes:
    if not isinstance(value, str):
        raise ValueError("adapters/runtime.py: bytes: must be a base64 string")
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error as error:
        raise ValueError("adapters/runtime.py: bytes: not valid base64") from error


def file_bytes_under(root: Path) -> Converter:
    base = root.resolve()

    def read(value: Any) -> bytes:
        if not isinstance(value, str) or not value:
            raise ValueError("adapters/runtime.py: file: must be a relative path")
        path = (base / value).resolve()
        if not path.is_relative_to(base):
            raise ValueError(f"adapters/runtime.py: file: '{value}' is outside {base}")
        return path.read_bytes()

    return read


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

    def development_options(
        self,
        *,
        models: Mapping[str, JsonFunction] | None = None,
        providers: Sequence[Any] = (),
        adapters: Mapping[Route, Adapter] | None = None,
    ) -> dict[str, Any]:
        return {
            "adapters": self.recorded(development_adapters(models or {}, providers, adapters)),
            "observers": [self],
            "result_observers": [self],
        }

    def events_of(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return tuple(record for record in self._events if record["run_id"] == run_id)

    def family_events_of(self, run_id: str) -> tuple[dict[str, Any], ...]:
        grouped = group_by_run(self._events)
        return tuple(
            dict(record) for record in run_with_children(run_id, grouped, children_by_run(grouped))
        )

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
        events = self.family_events_of(run_id)
        members = dict.fromkeys(record["run_id"] for record in events)
        recordings = self.recordings_of(events)
        result = to_execution_result(
            events,
            requests=requests_in(recordings),
            responses=responses_in(recordings),
            observations=[o for member in members for o in self.observations_of(member)],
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

    def principal_for(self, case: EvaluationCase) -> PrincipalContext:
        if case.principal is None:
            return DEFAULT_PRINCIPAL
        principal = self._principals.get(case.principal)
        if principal is None:
            raise KeyError(
                f"adapters/runtime.py: principal '{case.principal}': "
                "not configured in AgentTarget(principals=...)"
            )
        return principal

    async def execute(self, case: EvaluationCase) -> ExecutionResult:
        external_id = f"{case.case_id}-{uuid.uuid4().hex[:12]}"
        run_id = external_id
        principal = self.principal_for(case)
        try:
            async with self._runtime.run(external_id, principal) as context:
                run_id = context.run_id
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
        external_id = f"{case.case_id}-{uuid.uuid4().hex[:12]}"
        run_id = external_id
        try:
            async with self._runtime.run(external_id) as context:
                run_id = context.run_id
                returned = await self._block(context, **self._fixed, **self._arguments(case))
        except Exception as error:
            failed = self._collector.result_of(run_id)
            return BlockOutcome(case=case, error=type(error).__name__, result=failed)
        result = self._collector.result_of(run_id, returned, finished=True)
        return BlockOutcome(case=case, output=result.output, result=result)

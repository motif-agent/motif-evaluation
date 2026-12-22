import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
HEX_PREFIX = "0x"


@dataclass(frozen=True)
class SpanEvent:
    name: str
    at_ns: int
    attributes: Mapping[str, Any]


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    start_ns: int
    end_ns: int
    attributes: Mapping[str, Any] = field(default_factory=dict)
    events: tuple[SpanEvent, ...] = ()
    failed: bool = False
    status_message: str = ""
    truncated: bool = False


def timestamp_of(nanoseconds: int) -> str:
    return (EPOCH + timedelta(microseconds=nanoseconds // 1000)).isoformat()


def nanoseconds_of(timestamp: str) -> int:
    delta = datetime.fromisoformat(timestamp) - EPOCH
    return (delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds) * 1000


def any_value(value: Mapping[str, Any]) -> Any:
    if "intValue" in value:
        return int(value["intValue"])
    if "arrayValue" in value:
        return [any_value(item) for item in value["arrayValue"].get("values", ())]
    if "kvlistValue" in value:
        return attributes_of(value["kvlistValue"].get("values", ()))
    return next(iter(value.values()), None)


def attributes_of(pairs: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    return {pair["key"]: any_value(pair.get("value", {})) for pair in pairs}


def otlp_span(raw: Mapping[str, Any]) -> Span:
    status = raw.get("status", {})
    return Span(
        trace_id=raw["traceId"],
        span_id=raw["spanId"],
        parent_id=raw.get("parentSpanId") or None,
        name=raw.get("name", ""),
        start_ns=int(raw["startTimeUnixNano"]),
        end_ns=int(raw["endTimeUnixNano"]),
        attributes=attributes_of(raw.get("attributes", ())),
        events=tuple(
            SpanEvent(
                event.get("name", ""),
                int(event["timeUnixNano"]),
                attributes_of(event.get("attributes", ())),
            )
            for event in raw.get("events", ())
        ),
        failed=status.get("code") in (2, "STATUS_CODE_ERROR"),
        status_message=status.get("message", ""),
        truncated=bool(raw.get("droppedEventsCount") or raw.get("droppedAttributesCount")),
    )


def sdk_span(raw: Mapping[str, Any]) -> Span:
    status = raw.get("status") or {}
    parent = raw.get("parent_id")
    return Span(
        trace_id=raw["context"]["trace_id"].removeprefix(HEX_PREFIX),
        span_id=raw["context"]["span_id"].removeprefix(HEX_PREFIX),
        parent_id=parent.removeprefix(HEX_PREFIX) if parent else None,
        name=raw.get("name", ""),
        start_ns=nanoseconds_of(raw["start_time"]),
        end_ns=nanoseconds_of(raw["end_time"]),
        attributes=raw.get("attributes") or {},
        events=tuple(
            SpanEvent(
                event["name"], nanoseconds_of(event["timestamp"]), event.get("attributes") or {}
            )
            for event in raw.get("events") or ()
        ),
        failed=status.get("status_code") == "ERROR",
        status_message=status.get("description") or "",
    )


def spans_in(document: Any) -> list[Span]:
    if isinstance(document, list):
        return [span for item in document for span in spans_in(item)]
    if not isinstance(document, dict):
        raise ValueError("a trace record must be a JSON object")
    if "resourceSpans" in document:
        return [
            otlp_span(raw)
            for resource in document["resourceSpans"]
            for scope in resource.get("scopeSpans", ())
            for raw in scope.get("spans", ())
        ]
    if "context" in document:
        return [sdk_span(document)]
    if "resourceLogs" in document or "resourceMetrics" in document:
        return []
    raise ValueError("neither OTLP JSON (resourceSpans) nor an OpenTelemetry SDK span")


def documents_of(text: str) -> Iterable[tuple[int, Any]]:
    """JSON documents one after another: one per line, or one pretty-printed over many lines."""
    decoder = json.JSONDecoder()
    position, line = 0, 1
    while True:
        start = position
        while position < len(text) and text[position].isspace():
            position += 1
        line += text.count("\n", start, position)
        if position == len(text):
            return
        start = position
        try:
            document, position = decoder.raw_decode(text, position)
        except ValueError as error:
            raise ValueError(f"{line}: not valid JSON ({error})") from error
        yield line, document
        line += text.count("\n", start, position)


def read_spans(path: Path) -> list[Span]:
    found: dict[tuple[str, str], Span] = {}
    try:
        for line, document in documents_of(path.read_text(encoding="utf-8")):
            try:
                for span in spans_in(document):
                    found[(span.trace_id, span.span_id)] = span
            except (KeyError, TypeError, AttributeError) as error:
                raise ValueError(f"{line}: not a readable span ({error!r})") from error
            except ValueError as error:
                raise ValueError(f"{line}: {error}") from error
    except ValueError as error:
        raise ValueError(f"{path}:{error}") from error
    return list(found.values())

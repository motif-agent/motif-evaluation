import base64
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("opentelemetry.sdk")
pytest.importorskip("opentelemetry.exporter.otlp.proto.common")

from google.protobuf.json_format import MessageToDict
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from motif.evaluation.cli import main

CASE = {
    "case_id": "refund-1",
    "question": "q",
    "type": "runtime",
    "expected_status": "succeeded",
    "expected_tool_calls": [{"name": "refund", "args": {"order": "A", "amount": 3}}],
}
MAPPING = "effects:\n  refund:\n    key: [order]\n"


def traced_run() -> list[Any]:
    memory, provider = InMemorySpanExporter(), TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    tracer = provider.get_tracer("any-framework")
    with tracer.start_as_current_span("invoke_agent shop") as agent:
        agent.set_attribute("motif.case_id", "refund-1")
        agent.set_attribute("gen_ai.operation.name", "invoke_agent")
        with tracer.start_as_current_span("execute_tool refund") as call:
            call.set_attribute("gen_ai.operation.name", "execute_tool")
            call.set_attribute("gen_ai.tool.name", "refund")
            arguments = json.dumps({"order": "A", "amount": 3})
            call.set_attribute("gen_ai.tool.call.arguments", arguments)
        try:
            with tracer.start_as_current_span("execute_tool notify") as call:
                call.set_attribute("gen_ai.operation.name", "execute_tool")
                call.set_attribute("gen_ai.tool.name", "notify")
                raise TimeoutError
        except TimeoutError:
            pass
    return list(memory.get_finished_spans())


def as_otlp(spans: list[Any]) -> str:
    message = MessageToDict(encode_spans(spans))
    for resource in message["resourceSpans"]:
        for scope in resource["scopeSpans"]:
            for span in scope["spans"]:
                for name in ("traceId", "spanId", "parentSpanId"):
                    if name in span:
                        span[name] = base64.b64decode(span[name]).hex()
    return json.dumps(message)


def as_sdk(spans: list[Any]) -> str:
    return "\n".join(span.to_json() for span in spans)


@pytest.mark.parametrize("export", [as_otlp, as_sdk])
def test_a_trace_exported_by_the_sdk_is_scored_by_the_cli(export: Any, tmp_path: Path) -> None:
    trace, cases, mapping, output = (
        tmp_path / name for name in ("trace.json", "cases.jsonl", "mapping.yaml", "run.json")
    )
    trace.write_text(export(traced_run()))
    cases.write_text(json.dumps(CASE))
    mapping.write_text(MAPPING)
    command = ["run", "--cases", str(cases), "--otel", str(trace), "--output", str(output)]
    assert main([*command, "--otel-mapping", str(mapping)]) == 0
    (outcome,) = json.loads(output.read_text())["outcomes"]
    assert outcome["verdict"]["passed"], outcome["verdict"]
    steps = [(s["name"], s["status"]) for s in outcome["result"]["steps"]]
    assert steps == [("refund", "ok"), ("notify", "failed")]
    failed = [e for e in outcome["result"]["audit"] if e["event_type"] == "operation.failed"]
    assert [e["reason_code"] for e in failed] == ["TimeoutError"]
    assert main(["gate", "--run", str(output)]) == 0

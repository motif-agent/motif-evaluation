"""Names that frameworks use instead of the GenAI conventions, translated into those names."""

import ast
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from motif.evaluation.adapters.spans import Span

OPERATION = "gen_ai.operation.name"
TOOL_NAME = "gen_ai.tool.name"
ARGUMENTS = "gen_ai.tool.call.arguments"
OUTPUT_MESSAGES = "gen_ai.output.messages"
CONTENT_EVENT = "gen_ai.client.inference.operation.details"
NAMED_OPERATIONS = {"execute_tool ": "execute_tool", "invoke_agent ": "invoke_agent"}
TRACELOOP_OPERATIONS = {
    "tool": "execute_tool",
    "agent": "invoke_agent",
    "workflow": "invoke_agent",
}
WRAPPER_KEYS = frozenset({"args", "kwargs", "sanitize_inputs_outputs"})


def decoded(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def python_literal(text: str) -> Any:
    """LangChain records tool input as the text of a Python dict, not as JSON."""
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None


def is_schema(value: Mapping[str, Any]) -> bool:
    if value.get("type") == "object" and "properties" in value:
        return True
    return bool(value) and all(isinstance(v, dict) and "type" in v for v in value.values())


def as_arguments(value: Any) -> dict[str, Any] | None:
    """The arguments of a call, without the wrapper some instrumentations put around them."""
    value = decoded(value)
    if isinstance(value, str):
        value = python_literal(value)
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("input_str"), str) and "tags" in value:
        return as_arguments(value["input_str"])
    if isinstance(value.get("kwargs"), dict) and value.keys() <= WRAPPER_KEYS:
        return None if value.get("args") else dict(value["kwargs"])
    if isinstance(value.get("input"), dict) and value.keys() == {"input", "options"}:
        return dict(value["input"])
    return value


def google_message(response: Any) -> str | None:
    content = response.get("content") if isinstance(response, dict) else None
    listed = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(listed, list):
        return None
    parts: list[dict[str, Any]] = []
    for part in listed:
        call = part.get("function_call") if isinstance(part, dict) else None
        if isinstance(call, dict):
            parts.append(
                {
                    "type": "tool_call",
                    "id": call.get("id"),
                    "name": call.get("name"),
                    "arguments": call.get("args"),
                }
            )
        elif isinstance(part, dict) and "text" in part:
            parts.append({"type": "text", "content": part["text"]})
    return json.dumps([{"role": "assistant", "parts": parts}])


def from_google_adk(span: Span, named: dict[str, Any]) -> None:
    if span.name == "call_llm" and "gen_ai.request.model" in named:
        named.setdefault(OPERATION, "chat")
        message = google_message(decoded(named.get("gcp.vertex.agent.llm_response")))
        if message is not None:
            named.setdefault(OUTPUT_MESSAGES, message)
    if "gcp.vertex.agent.tool_call_args" in named:
        named.setdefault(ARGUMENTS, named["gcp.vertex.agent.tool_call_args"])


def from_haystack(span: Span, named: dict[str, Any]) -> None:
    if span.name == "haystack.agent.step.tool" and "haystack.tool.name" in named:
        named.setdefault(OPERATION, "execute_tool")
        named.setdefault(TOOL_NAME, named["haystack.tool.name"])
        if "haystack.agent.step.tool.input" in named:
            named.setdefault(ARGUMENTS, named["haystack.agent.step.tool.input"])
        if named.get("haystack.tool.error") is True:
            named.setdefault("error.type", "error")
    elif span.name == "haystack.agent.step.llm":
        named.setdefault(OPERATION, "chat")
        output = decoded(named.get("haystack.agent.step.llm.output"))
        if isinstance(output, dict) and isinstance(output.get("replies"), list):
            named.setdefault(OUTPUT_MESSAGES, json.dumps(output["replies"]))
    elif span.name == "haystack.agent.run":
        named.setdefault(OPERATION, "invoke_agent")
        if "haystack.agent.output" in named:
            named.setdefault("output.value", named["haystack.agent.output"])


def from_traceloop(span: Span, named: dict[str, Any]) -> None:
    kind = named.get("traceloop.span.kind")
    if kind is None:
        return
    if kind == "task" and "tool.name" in named:
        kind = "tool"
        named.setdefault(TOOL_NAME, named["tool.name"])
    if kind in TRACELOOP_OPERATIONS:
        named.setdefault(OPERATION, TRACELOOP_OPERATIONS[kind])
    if kind == "tool":
        if "traceloop.entity.name" in named:
            named.setdefault(TOOL_NAME, named["traceloop.entity.name"])
        if "tool.arguments" in named:
            named.setdefault(ARGUMENTS, named["tool.arguments"])
        output = decoded(named.get("traceloop.entity.output"))
        returned = output.get("tool_output") if isinstance(output, dict) else None
        if isinstance(returned, dict) and returned.get("is_error") is True:
            named.setdefault("error.type", "error")
    elif "traceloop.entity.output" in named:
        named.setdefault("output.value", named["traceloop.entity.output"])


def from_crewai(span: Span, named: dict[str, Any]) -> None:
    if "crewai.crew.result" in named:
        named.setdefault("output.value", named["crewai.crew.result"])


def from_semantic_kernel(span: Span, named: dict[str, Any]) -> None:
    if str(named.get(OPERATION, "")).startswith("chat."):
        named[OPERATION] = "chat"
    if "gen_ai.agent.invocation_output" in named:
        named.setdefault(OUTPUT_MESSAGES, named["gen_ai.agent.invocation_output"])


def from_llama_index(span: Span, named: dict[str, Any]) -> None:
    if span.name.endswith("._prepare_chat_with_tools"):
        named["openinference.span.kind"] = "CHAIN"


def from_dspy(span: Span, named: dict[str, Any]) -> None:
    if named.get("openinference.span.kind") == "TOOL" and span.name.endswith(".__call__"):
        named.setdefault("tool.name", span.name.removesuffix(".__call__"))


DIALECTS: tuple[Callable[[Span, dict[str, Any]], None], ...] = (
    from_google_adk,
    from_haystack,
    from_traceloop,
    from_crewai,
    from_semantic_kernel,
    from_llama_index,
    from_dspy,
)


def standardized(span: Span) -> Span:
    named: dict[str, Any] = {}
    for event in span.events:
        if event.name == CONTENT_EVENT:
            named.update(event.attributes)
    named.update(span.attributes)
    for prefix, operation in NAMED_OPERATIONS.items():
        if OPERATION not in named and span.name.startswith(prefix):
            named[OPERATION] = operation
            if operation == "execute_tool":
                named.setdefault(TOOL_NAME, span.name.removeprefix(prefix))
    for translate in DIALECTS:
        translate(span, named)
    return replace(span, attributes=named)


def text_of(message: Any) -> str | None:
    """The words of one message; None when it has none, as when it only asks for a tool."""
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return None
    for nested in ("data", "kwargs"):
        if isinstance(message.get(nested), dict):
            return text_of(message[nested])
    content = message.get("parts", message.get("content"))
    if isinstance(content, str):
        return content
    found: list[str] = []
    for part in content if isinstance(content, list) else ():
        if isinstance(part, dict) and part.get("type", "text") == "text":
            words = part.get("content", part.get("text"))
            if words is not None:
                found.append(str(words))
    return "\n".join(found) if found else None


def answer_in(output: Any) -> tuple[bool, Any]:
    """The answer in a recorded output that may also hold the conversation or bookkeeping."""
    if not isinstance(output, dict):
        return True, output
    if isinstance(output.get("messages"), list):
        text = text_of(output["messages"][-1]) if output["messages"] else None
        return text is not None, None if text is None else decoded(text)
    if isinstance(output.get("outputs"), dict):
        return answer_in(output["outputs"])
    if "raw" in output and "tasks_output" in output:
        return True, decoded(output["raw"])
    if "history" in output and "termination_reason" in output:
        return True, {k: v for k, v in output.items() if k not in ("history", "termination_reason")}
    if "invocation_id" in output and isinstance(output.get("content"), dict):
        text = text_of(output["content"])
        return text is not None, None if text is None else decoded(text)
    inner = next(iter(output.values())) if len(output) == 1 else None
    if isinstance(inner, dict) and isinstance(inner.get("messages"), list):
        return answer_in(inner)
    return True, output


__all__ = ["answer_in", "as_arguments", "decoded", "is_schema", "standardized", "text_of"]

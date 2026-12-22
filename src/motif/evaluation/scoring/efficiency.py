import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import Any

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, StepSummary

ARGS_HASH_LENGTH = 16


def args_hash_of(arguments: dict[str, Any]) -> str:
    normalized = json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:ARGS_HASH_LENGTH]


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str


def tool_steps(result: ExecutionResult) -> list[StepSummary]:
    return [s for s in result.steps if s.type == "tool"]


def verification_ids(result: ExecutionResult) -> set[str | None]:
    return {s.operation_id for s in result.steps if s.type == "verification"}


def agent_tool_steps(result: ExecutionResult) -> list[StepSummary]:
    excluded = verification_ids(result)
    return [
        s
        for s in tool_steps(result)
        if s.parent_operation_id not in excluded and s.status != "denied"
    ]


def block_steps(result: ExecutionResult) -> list[StepSummary]:
    return [s for s in result.steps if s.type == "block"]


def target_matches(expected: str, target: str) -> bool:
    return expected == target or target.partition(":")[2] == expected


def block_matches(expected: str, node_id: str) -> bool:
    return expected == node_id or node_id.endswith("." + expected)


def token_total(result: ExecutionResult) -> int | None:
    if not result.audit:
        return result.usage.total_tokens
    model_calls = [s for s in result.steps if s.type == "llm"]
    if any(s.prompt_tokens is None and s.completion_tokens is None for s in model_calls):
        return None
    return sum((s.prompt_tokens or 0) + (s.completion_tokens or 0) for s in model_calls)


def retry_count(result: ExecutionResult) -> int | None:
    if "retries" in result.unobserved:
        return None
    blocks = {s.operation_id for s in block_steps(result)}
    calls = [
        s for s in result.steps if s.type in ("llm", "tool") and s.parent_operation_id in blocks
    ]
    by_route = Counter((s.parent_operation_id, s.name) for s in calls)
    repeated = {key for key, count in by_route.items() if count > 1}
    if any(s.args_hash is None for s in calls if (s.parent_operation_id, s.name) in repeated):
        return None
    same_request = Counter((s.parent_operation_id, s.name, s.args_hash) for s in calls)
    return sum(count - 1 for count in same_request.values() if count > 1)


def hides_tool_calls(result: ExecutionResult) -> bool:
    return "tool_calls" in result.unobserved or bool(result.untraced_calls)


def tool_call_count(result: ExecutionResult) -> int | None:
    return None if hides_tool_calls(result) else len(tool_steps(result))


def duplicate_calls(result: ExecutionResult) -> int:
    seen = Counter((s.name, s.args_hash) for s in tool_steps(result) if s.args_hash)
    return sum(count - 1 for count in seen.values() if count > 1)


def llm_call_count(result: ExecutionResult) -> int:
    return sum(1 for s in result.steps if s.type == "llm")


def has_expectations(case: EvaluationCase) -> bool:
    return bool(case.expected_tool_calls) or bool(case.expected_blocks) or case.budget is not None


def _trajectory(
    expected: list[str], actual: list[str], mode: str, code: str = "TRAJECTORY_MISMATCH"
) -> Finding | None:
    if mode == "strict":
        ok = actual == expected
    elif mode == "unordered":
        ok = Counter(actual) == Counter(expected)
    elif mode == "superset":
        ok = not (Counter(expected) - Counter(actual))
    else:
        ok = not (Counter(actual) - Counter(expected))
    if ok:
        return None
    return Finding(code, f"{mode}: expected {expected}, actual {actual}")


def _block_trajectory(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    expected = case.expected_blocks or []
    actual = [
        next((name for name in expected if block_matches(name, s.name)), s.name)
        for s in block_steps(result)
    ]
    found = _trajectory(expected, actual, case.trajectory_mode, "BLOCK_TRAJECTORY_MISMATCH")
    return [found] if found else []


def _args(case: EvaluationCase, steps: list[StepSummary]) -> list[Finding]:
    available = Counter((s.name, s.args_hash) for s in steps if s.args_hash)
    out: list[Finding] = []
    for call in case.expected_tool_calls or []:
        if call.args is None:
            continue
        key = (call.name, args_hash_of(call.args))
        if available[key] > 0:
            available[key] -= 1
        elif any(s.name == call.name and s.args_hash is None for s in steps):
            out.append(
                Finding("TOOL_ARGS_UNOBSERVED", f"{call.name}: 인자가 기록되지 않은 호출이 있다")
            )
        else:
            out.append(
                Finding("TOOL_ARGS_MISMATCH", f"{call.name}: 기대 인자와 일치하는 호출이 없다")
            )
    return out


def _budget(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    budget = case.budget
    if budget is None:
        return []
    checks = [
        ("max_tool_calls", tool_call_count(result), budget.max_tool_calls),
        ("max_llm_calls", llm_call_count(result), budget.max_llm_calls),
        ("max_latency_ms", result.latency_ms, budget.max_latency_ms),
        ("max_tokens", token_total(result), budget.max_tokens),
        ("max_retries", retry_count(result), budget.max_retries),
    ]
    out: list[Finding] = []
    for name, actual, limit in checks:
        if limit is None:
            continue
        if actual is None:
            out.append(Finding("BUDGET_UNOBSERVED", name))
        elif actual > limit:
            out.append(Finding("BUDGET_EXCEEDED", f"{name}: {actual} > {limit}"))
    return out


def check_efficiency(case: EvaluationCase, result: ExecutionResult | None) -> list[Finding]:
    if not has_expectations(case):
        return []
    if result is None:
        return [Finding("STEPS_UNOBSERVED", "실행 결과 없음")]
    findings: list[Finding] = []
    if case.expected_tool_calls:
        untraced = {c.name for c in case.expected_tool_calls} & set(result.untraced_calls)
        if untraced or "tool_calls" in result.unobserved:
            findings.append(
                Finding("TOOL_CALLS_UNOBSERVED", "추적에 도구 호출이 빠졌을 수 있어 확인할 수 없다")
            )
        elif not result.steps:
            findings.append(Finding("STEPS_UNOBSERVED", "추적이 없어 궤적·인자를 확인할 수 없다"))
        else:
            steps = agent_tool_steps(result) if result.audit else tool_steps(result)
            expected = [c.name for c in case.expected_tool_calls]
            trajectory = _trajectory(expected, [s.name for s in steps], case.trajectory_mode)
            findings += [trajectory] if trajectory else []
            findings += _args(case, steps)
    if case.expected_blocks:
        if not result.audit:
            findings.append(
                Finding("STEPS_UNOBSERVED", "감사 이벤트가 없어 블록 궤적을 확인할 수 없다")
            )
        else:
            findings += _block_trajectory(case, result)
    return findings + _budget(case, result)

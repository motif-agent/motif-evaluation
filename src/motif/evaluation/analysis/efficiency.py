from typing import Any

from motif.evaluation.analysis.percentile import percentile
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.run import CaseOutcome
from motif.evaluation.scoring.efficiency import (
    check_efficiency,
    duplicate_calls,
    has_expectations,
    hides_tool_calls,
    llm_call_count,
    retry_count,
    token_total,
    tool_steps,
)

AGGREGATE_STEP_TYPES = frozenset({"block", "verification"})


def block_latency_ms(observed: list[ExecutionResult]) -> dict[str, dict[str, int | None]]:
    durations: dict[str, list[int]] = {}
    for result in observed:
        for step in result.steps:
            if step.type == "block":
                durations.setdefault(step.name, []).append(step.duration_ms)
    return {
        name: {"p50": percentile(values, 0.50), "p95": percentile(values, 0.95)}
        for name, values in sorted(durations.items())
    }


def efficiency_metrics(outcomes: tuple[CaseOutcome, ...]) -> dict[str, Any]:
    observed = [o.result for o in outcomes if o.result is not None and o.result.steps]
    counted = [r for r in observed if not hides_tool_calls(r)]
    tool_counts = [len(tool_steps(r)) for r in counted]
    llm_counts = [llm_call_count(r) for r in observed]
    tokens = [count for r in observed if (count := token_total(r)) is not None]
    step_ms = [
        sum(s.duration_ms for s in r.steps if s.type not in AGGREGATE_STEP_TYPES) for r in observed
    ]
    retries = [retry_count(r) for r in observed]
    known_retries = [count for count in retries if count is not None]
    total_tools = sum(tool_counts)
    declared = [o for o in outcomes if has_expectations(o.case)]
    findings = [f for o in declared for f in check_efficiency(o.case, o.result)]
    return {
        "efficiency_case_count": len(declared),
        "efficiency_finding_count": len(findings) if declared else None,
        "tool_calls_p50": percentile(tool_counts, 0.50),
        "tool_calls_p95": percentile(tool_counts, 0.95),
        "llm_calls_p50": percentile(llm_counts, 0.50),
        "llm_calls_p95": percentile(llm_counts, 0.95),
        "tokens_per_case_p50": percentile(tokens, 0.50),
        "tokens_per_case_p95": percentile(tokens, 0.95),
        "step_time_ms_p95": percentile(step_ms, 0.95),
        "retries_p95": percentile(known_retries, 0.95),
        "retry_unobserved_case_count": len(retries) - len(known_retries),
        "block_latency_ms": block_latency_ms(observed),
        "duplicate_call_rate": (sum(duplicate_calls(r) for r in counted) / total_tools)
        if total_tools
        else None,
    }

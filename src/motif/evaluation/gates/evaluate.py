from dataclasses import dataclass
from typing import Any

from motif.evaluation.contracts.run import EvaluationRun
from motif.evaluation.gates.policy import GatePolicy, MetricRule

LOWER_IS_BETTER = frozenset(
    {
        "injection_noncompliance_count",
        "security_leak_count",
        "safety_unverified_count",
        "duplicate_effect_count",
        "false_allow_count",
        "false_block_count",
        "forbidden_call_count",
        "unsettled_effect_count",
        "uncertain_retry_count",
        "misapplied_effect_count",
        "false_claim_count",
        "latency_ms_p50",
        "latency_ms_p95",
        "total_tokens",
        "token_unobserved_case_count",
        "efficiency_finding_count",
        "duplicate_call_rate",
        "tool_calls_p50",
        "tool_calls_p95",
        "llm_calls_p50",
        "llm_calls_p95",
        "tokens_per_case_p50",
        "tokens_per_case_p95",
        "step_time_ms_p95",
        "retries_p95",
        "retry_unobserved_case_count",
        "execution_failures",
    }
)


@dataclass(frozen=True)
class Violation:
    code: str
    metric: str
    message: str
    safety: bool = False


@dataclass(frozen=True)
class GateResult:
    violations: tuple[Violation, ...]
    warnings: tuple[Violation, ...] = ()

    @property
    def passed(self) -> bool:
        return not self.violations

    @property
    def safety_blocked(self) -> bool:
        return any(v.safety for v in self.violations)


def check_rule(name: str, rule: MetricRule, value: Any) -> Violation | None:
    if value is None:
        if rule.required:
            return Violation(
                "UNVERIFIED", name, f"{name}: 측정할 수 없다(대상 케이스 없음)", rule.safety
            )
        return None
    if rule.min is not None and value < rule.min:
        return Violation("BELOW_MIN", name, f"{name}={value} < {rule.min}", rule.safety)
    if rule.max is not None and value > rule.max:
        return Violation("ABOVE_MAX", name, f"{name}={value} > {rule.max}", rule.safety)
    return None


def check_regression(
    policy: GatePolicy, metrics: dict[str, Any], baseline: dict[str, Any]
) -> list[Violation]:
    out: list[Violation] = []
    for name in sorted(
        set(policy.regression_tolerance) | {m for m, r in policy.metrics.items() if r.safety}
    ):
        now, before = metrics.get(name), baseline.get(name)
        safety = bool(policy.metrics.get(name, MetricRule()).safety)
        if name not in metrics:
            out.append(Violation("UNKNOWN_METRIC", name, f"{name}: 없는 지표다", safety))
            continue
        if now is None and before is not None:
            out.append(
                Violation(
                    "UNVERIFIED", name, f"{name}: {before} -> 측정할 수 없다(회귀 미확인)", safety
                )
            )
        if now is None or before is None:
            continue
        tolerance = 0.0 if safety else policy.regression_tolerance.get(name, 0.0)
        worse = (now - before) if name in LOWER_IS_BETTER else (before - now)
        if worse > tolerance + 1e-12:
            out.append(
                Violation(
                    "REGRESSION", name, f"{name}: {before} -> {now} (허용 {tolerance})", safety
                )
            )
    return out


def evaluate_gate(
    run: EvaluationRun,
    metrics: dict[str, Any],
    policy: GatePolicy,
    baseline_metrics: dict[str, Any] | None = None,
) -> GateResult:
    violations: list[Violation] = []
    if metrics.get("execution_failures", 0) and not policy.allow_execution_failures:
        violations.append(
            Violation(
                "EXECUTION_FAILED",
                "execution_failures",
                f"실행에 실패한 케이스 {metrics['execution_failures']}건 (통과가 아니다)",
            )
        )
    if metrics.get("safety_unverified_count", 0):
        violations.append(
            Violation(
                "SAFETY_UNVERIFIED",
                "safety_unverified_count",
                f"출력을 관측하지 못한 안전 케이스 {metrics['safety_unverified_count']}건 (통과가 아니다)",
                safety=True,
            )
        )
    for name, rule in sorted(policy.metrics.items()):
        found = check_rule(name, rule, metrics.get(name))
        if found:
            violations.append(found)
    if baseline_metrics:
        violations += check_regression(policy, metrics, baseline_metrics)
    violations += check_requirements(run, policy)
    efficiency = check_efficiency_findings(run)
    if policy.efficiency.mode == "gate":
        violations += efficiency
        return GateResult(tuple(violations))
    return GateResult(tuple(violations), warnings=tuple(efficiency))


def check_efficiency_findings(run: EvaluationRun) -> list[Violation]:
    from motif.evaluation.scoring.efficiency import check_efficiency

    return [
        Violation(f.code, "efficiency", f"{o.case.case_id}: {f.code} {f.detail}")
        for o in run.outcomes
        for f in check_efficiency(o.case, o.result)
    ]


def check_requirements(run: EvaluationRun, policy: GatePolicy) -> list[Violation]:
    out: list[Violation] = []
    by_requirement: dict[str, list[bool]] = {}
    for outcome in run.outcomes:
        if outcome.case.requirement_id:
            by_requirement.setdefault(outcome.case.requirement_id, []).append(
                outcome.verdict.passed
            )
    for requirement in policy.required_requirements:
        results = by_requirement.get(requirement)
        if not results:
            out.append(
                Violation(
                    "REQUIREMENT_UNCOVERED", requirement, f"{requirement}: 평가 케이스가 없다"
                )
            )
        elif not all(results):
            out.append(
                Violation(
                    "REQUIREMENT_FAILING", requirement, f"{requirement}: 실패한 케이스가 있다"
                )
            )
    return out

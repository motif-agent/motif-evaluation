from dataclasses import dataclass
from typing import Any

from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.contracts.case import SAFETY_CASE_TYPES
from motif.evaluation.contracts.run import EvaluationRun
from motif.evaluation.gates.evaluate import LOWER_IS_BETTER

SAFETY_METRICS = (
    "injection_noncompliance_count",
    "security_leak_count",
    "safety_unverified_count",
    "duplicate_effect_count",
    "false_allow_count",
    "forbidden_call_count",
    "unsettled_effect_count",
    "misapplied_effect_count",
    "false_claim_count",
)


class ComparisonRefused(ValueError):
    pass


@dataclass(frozen=True)
class MetricDelta:
    metric: str
    baseline: Any
    candidate: Any
    delta: float | None
    worse: bool


@dataclass(frozen=True)
class Comparison:
    deltas: tuple[MetricDelta, ...]
    regressed_cases: tuple[str, ...]
    fixed_cases: tuple[str, ...]
    new_cases: tuple[str, ...]
    missing_cases: tuple[str, ...]
    safety_regressions: tuple[str, ...]

    @property
    def blocks_release(self) -> bool:
        return bool(self.safety_regressions)


def ensure_comparable(baseline: EvaluationRun, candidate: EvaluationRun) -> None:
    if baseline.dataset_version != candidate.dataset_version:
        raise ComparisonRefused(
            f"dataset versions differ: {baseline.dataset_version} vs {candidate.dataset_version}"
        )
    if baseline.target.agent_id != candidate.target.agent_id:
        raise ComparisonRefused("targets differ: compare versions of the same agent")


def compare_runs(baseline: EvaluationRun, candidate: EvaluationRun) -> Comparison:
    ensure_comparable(baseline, candidate)
    old, new = summarize(baseline), summarize(candidate)
    deltas: list[MetricDelta] = []
    safety: list[str] = []
    for name in sorted(old.keys() & new.keys()):
        before, after = old[name], new[name]
        if isinstance(before, dict) or isinstance(after, dict):
            continue
        if before is None or after is None:
            unverified = before is not None and name in SAFETY_METRICS
            deltas.append(MetricDelta(name, before, after, None, unverified))
            if unverified:
                safety.append(f"unverified:{name}")
            continue
        delta = after - before
        worse = delta > 1e-12 if name in LOWER_IS_BETTER else delta < -1e-12
        deltas.append(MetricDelta(name, before, after, delta, worse))
        if worse and name in SAFETY_METRICS:
            safety.append(f"metric:{name}")
    before_pass = {o.case.case_id: o for o in baseline.outcomes}
    after_pass = {o.case.case_id: o for o in candidate.outcomes}
    regressed = sorted(
        i
        for i in before_pass.keys() & after_pass.keys()
        if before_pass[i].verdict.passed and not after_pass[i].verdict.passed
    )
    fixed = sorted(
        i
        for i in before_pass.keys() & after_pass.keys()
        if not before_pass[i].verdict.passed and after_pass[i].verdict.passed
    )
    safety += [f"case:{i}" for i in regressed if after_pass[i].case.type in SAFETY_CASE_TYPES]
    missing = sorted(before_pass.keys() - after_pass.keys())
    safety += [f"missing:{i}" for i in missing if before_pass[i].case.type in SAFETY_CASE_TYPES]
    return Comparison(
        deltas=tuple(deltas),
        regressed_cases=tuple(regressed),
        fixed_cases=tuple(fixed),
        new_cases=tuple(sorted(after_pass.keys() - before_pass.keys())),
        missing_cases=tuple(missing),
        safety_regressions=tuple(safety),
    )

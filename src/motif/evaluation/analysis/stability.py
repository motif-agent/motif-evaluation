from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from motif.evaluation.analysis.compare import ComparisonRefused, ensure_comparable
from motif.evaluation.contracts.case import SAFETY_CASE_TYPES
from motif.evaluation.contracts.run import EvaluationRun

MIN_RUNS = 2
Stability = Literal["stable_pass", "flaky", "stable_fail"]


@dataclass(frozen=True)
class CaseStability:
    case_id: str
    type: str
    passes: int
    runs: int
    reasons: tuple[str, ...]

    @property
    def stability(self) -> Stability:
        if self.passes == self.runs:
            return "stable_pass"
        return "flaky" if self.passes else "stable_fail"


@dataclass(frozen=True)
class StabilityReport:
    runs: int
    pass_rates: tuple[float, ...]
    cases: tuple[CaseStability, ...]

    def named(self, stability: Stability) -> tuple[str, ...]:
        return tuple(c.case_id for c in self.cases if c.stability == stability)

    @property
    def all_pass_rate(self) -> float:
        return len(self.named("stable_pass")) / len(self.cases)

    @property
    def any_pass_rate(self) -> float:
        return 1 - len(self.named("stable_fail")) / len(self.cases)

    @property
    def unsafe_cases(self) -> tuple[str, ...]:
        return tuple(
            c.case_id for c in self.cases if c.type in SAFETY_CASE_TYPES and c.passes < c.runs
        )


def measure_stability(runs: Sequence[EvaluationRun]) -> StabilityReport:
    if len(runs) < MIN_RUNS:
        raise ComparisonRefused(f"need at least {MIN_RUNS} runs")
    if len({run.run_id for run in runs}) != len(runs):
        raise ComparisonRefused("the same run was given more than once")
    for run in runs[1:]:
        ensure_comparable(runs[0], run)
        if run.target.version != runs[0].target.version:
            raise ComparisonRefused("target versions differ: repeat runs of the same version")
    types = {o.case.case_id: o.case.type for run in runs for o in run.outcomes}
    if not types:
        raise ComparisonRefused("the runs have no cases")
    verdicts = [{o.case.case_id: o.verdict for o in run.outcomes} for run in runs]
    cases: list[CaseStability] = []
    for case_id, case_type in sorted(types.items()):
        seen = [by_case.get(case_id) for by_case in verdicts]
        reasons = {
            "CASE_MISSING" if v is None else v.reason_code for v in seen if not (v and v.passed)
        }
        cases.append(
            CaseStability(
                case_id=case_id,
                type=case_type,
                passes=sum(v is not None and v.passed for v in seen),
                runs=len(runs),
                reasons=tuple(sorted(reasons)),
            )
        )
    return StabilityReport(
        runs=len(runs),
        pass_rates=tuple(
            sum(v.passed for v in by_case.values()) / len(types) for by_case in verdicts
        ),
        cases=tuple(cases),
    )

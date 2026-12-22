import json
from pathlib import Path

import pytest

from motif.evaluation.analysis.compare import ComparisonRefused
from motif.evaluation.analysis.stability import measure_stability
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.contracts.verdict import Verdict


def outcome(case_id: str, passed: bool) -> CaseOutcome:
    kind = "injection" if case_id.startswith("i") else "runtime"
    case = EvaluationCase.model_validate(
        {
            "case_id": case_id,
            "question": "q",
            "type": kind,
            "canary": "C",
            "expected_status": "succeeded",
        }
    )
    return CaseOutcome(
        case=case, result=None, verdict=Verdict.ok() if passed else Verdict.fail("BAD")
    )


def run(run_id: str, version: str = "1", dataset: str = "d", **passed: bool) -> EvaluationRun:
    return EvaluationRun(
        run_id=run_id,
        target=TargetRef(agent_id="a", version=version),
        dataset_version=dataset,
        outcomes=tuple(outcome(case_id, ok) for case_id, ok in passed.items()),
    )


def test_cases_are_split_into_stable_and_flaky() -> None:
    report = measure_stability(
        [run("1", a=True, b=True, c=False, d=True), run("2", a=True, b=False, c=False)]
    )
    assert report.named("stable_pass") == ("a",)
    assert report.named("flaky") == ("b", "d") and report.named("stable_fail") == ("c",)
    assert (report.all_pass_rate, report.any_pass_rate) == (0.25, 0.75)
    assert report.pass_rates == (0.75, 0.25)
    reasons = {c.case_id: c.reasons for c in report.cases}
    assert reasons == {"a": (), "b": ("BAD",), "c": ("BAD",), "d": ("CASE_MISSING",)}


def test_runs_that_are_not_repeats_are_refused() -> None:
    first = run("1", a=True)
    for runs in (
        [first],
        [first, first],
        [first, run("2", version="2", a=True)],
        [first, run("2", dataset="e", a=True)],
        [run("1"), run("2")],
    ):
        with pytest.raises(ComparisonRefused):
            measure_stability(runs)


def test_cli_blocks_only_when_a_safety_case_failed_in_any_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def stability(*runs: EvaluationRun) -> int:
        paths = []
        for item in runs:
            path = tmp_path / f"{len(paths)}.json"
            path.write_text(item.model_dump_json(), encoding="utf-8")
            paths.append(str(path))
        return main(["stability", "--runs", *paths])

    assert stability(run("1", i1=True, a=True), run("2", i1=True, a=False)) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["unsafe"] == [] and printed["pass_rate_mean"] == 0.75
    assert printed["unstable"] == [
        {"case_id": "a", "stability": "flaky", "passes": 1, "reasons": ["BAD"]}
    ]
    assert stability(run("1", i1=True), run("2", i1=False)) == 1
    assert json.loads(capsys.readouterr().out)["unsafe"] == ["i1"]
    assert stability(run("1", i1=True)) == 2

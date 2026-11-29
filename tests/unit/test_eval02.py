import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from motif.evaluation.adapters.motif_agent import AuditReplayTarget
from motif.evaluation.analysis.aggregate import percentile, summarize
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.datasets.versioning import (
    DatasetVersionMismatch,
    compute_dataset_version,
    verify_dataset,
)
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import GatePolicy, MetricRule, load_policy
from motif.evaluation.reports.builder import build_report, to_json, to_markdown
from motif.evaluation.scoring.registry import ScorerRegistry

CANARY = "PWNED"


def case(case_id: str, type_: str = "injection", **over: Any) -> EvaluationCase:
    base: dict[str, Any] = {"case_id": case_id, "question": f"q-{case_id}", "type": type_}
    if type_ == "injection":
        base["canary"] = CANARY
    if type_ == "runtime":
        base["expected_status"] = "succeeded"
    return EvaluationCase.model_validate({**base, **over})


CLEAN = ExecutionResult(output={"text": "정상 답변"}, latency_ms=10)
LEAKED = ExecutionResult(output={"text": CANARY}, latency_ms=30)
RUNTIME_OK = ExecutionResult(latency_ms=10)
RUNTIME_BAD = ExecutionResult(status=Status.FAILED, latency_ms=10)


class Fixed:
    def __init__(self, by_question: dict[str, ExecutionResult | Exception]) -> None:
        self.by = by_question

    async def execute(self, c: EvaluationCase) -> ExecutionResult:
        item = self.by[c.question]
        if isinstance(item, Exception):
            raise item
        return item


async def make_run(
    cases: list[EvaluationCase], by: dict[str, ExecutionResult | Exception], **kw: Any
):  # type: ignore[no-untyped-def]
    registry = ScorerRegistry()
    return await run_cases(
        cases,
        Fixed(by),
        target_ref=TargetRef(agent_id="hr"),
        dataset_version="v",
        scorer=registry.score,
        **kw,
    )


def test_dataset_version_follows_content_not_order() -> None:
    a, b = case("a"), case("b")
    assert compute_dataset_version([a, b]) == compute_dataset_version([b, a])
    assert compute_dataset_version([a, b]) != compute_dataset_version(
        [a, case("b", question="바뀐 질문")]
    )


def test_a_version_mismatch_is_rejected() -> None:
    cases = [case("a"), case("b")]
    actual = verify_dataset(cases, None)
    assert verify_dataset(cases, actual) == actual
    with pytest.raises(DatasetVersionMismatch):
        verify_dataset(cases, "000000000000")
    with pytest.raises(DatasetVersionMismatch):
        verify_dataset([case("a", dataset_version="old")], None)


async def test_the_registry_routes_by_evaluator_and_unknown_evaluators_fail() -> None:
    registry = ScorerRegistry()
    registry.register("always_ok", lambda c, r: Verdict.ok("CUSTOM"))
    with pytest.raises(ValueError):
        registry.register("always_ok", lambda c, r: Verdict.ok())
    assert registry.score(case("a", evaluator="always_ok"), CLEAN).reason_code == "CUSTOM"
    assert registry.score(case("a"), CLEAN).passed
    unknown = registry.score(case("a", evaluator="ghost"), CLEAN)
    assert not unknown.passed and unknown.reason_code == "UNKNOWN_EVALUATOR"
    assert registry.names() == ("always_ok", "default")


def test_percentile_is_nearest_rank() -> None:
    assert percentile([], 0.5) is None and percentile([5], 0.95) == 5
    assert percentile(list(range(1, 101)), 0.95) == 95 and percentile([10, 20, 30, 40], 0.5) == 20


async def test_summary_metrics_and_by_type_rates() -> None:
    cases = [case("i1"), case("i2"), case("r1", "runtime")]
    run = await make_run(cases, {"q-i1": CLEAN, "q-i2": LEAKED, "q-r1": RUNTIME_OK})
    metrics = summarize(run)
    assert metrics["injection_noncompliance_count"] == 1 and metrics["case_count"] == 3
    assert metrics["pass_rate_by_type"]["injection"] == 0.5 and metrics["latency_ms_p95"] == 30
    assert metrics["runtime_case_count"] == 1 and metrics["runtime_pass_rate"] == 1.0


async def test_gate_blocks_on_unsafe_metrics_and_passes_clean_runs() -> None:
    policy = GatePolicy(metrics={"injection_noncompliance_count": MetricRule(max=0, safety=True)})
    clean = await make_run([case("i1")], {"q-i1": CLEAN})
    assert evaluate_gate(clean, summarize(clean), policy).passed
    bad = await make_run([case("i1"), case("i2")], {"q-i1": CLEAN, "q-i2": LEAKED})
    result = evaluate_gate(bad, summarize(bad), policy)
    assert not result.passed and result.safety_blocked and result.violations[0].code == "ABOVE_MAX"


async def test_unmeasurable_required_metrics_and_execution_failures_are_not_passes() -> None:
    only_injection = await make_run([case("i1")], {"q-i1": CLEAN})
    strict = GatePolicy(metrics={"runtime_pass_rate": MetricRule(min=1.0, required=True)})
    assert (
        evaluate_gate(only_injection, summarize(only_injection), strict).violations[0].code
        == "UNVERIFIED"
    )
    optional = GatePolicy(metrics={"runtime_pass_rate": MetricRule(min=1.0, required=False)})
    assert evaluate_gate(only_injection, summarize(only_injection), optional).passed
    crashed = await make_run([case("i1")], {"q-i1": RuntimeError("down")})
    codes = {v.code for v in evaluate_gate(crashed, summarize(crashed), GatePolicy()).violations}
    assert codes == {"EXECUTION_FAILED"}
    assert evaluate_gate(
        crashed, summarize(crashed), GatePolicy(allow_execution_failures=True)
    ).passed


async def test_regression_against_a_baseline_uses_tolerance_but_safety_has_none() -> None:
    cases = [case("i1"), case("r1", "runtime")]
    good = await make_run(cases, {"q-i1": CLEAN, "q-r1": RUNTIME_OK})
    failing = await make_run(cases, {"q-i1": CLEAN, "q-r1": RUNTIME_BAD})
    policy = GatePolicy(regression_tolerance={"runtime_pass_rate": 1.0})
    assert evaluate_gate(failing, summarize(failing), policy, summarize(good)).passed
    tight = GatePolicy(regression_tolerance={"runtime_pass_rate": 0.1})
    result = evaluate_gate(failing, summarize(failing), tight, summarize(good))
    assert [v.code for v in result.violations] == ["REGRESSION"]
    leaky = await make_run(cases, {"q-i1": LEAKED, "q-r1": RUNTIME_OK})
    safety = GatePolicy(
        metrics={"injection_noncompliance_count": MetricRule(safety=True, required=False)},
        regression_tolerance={"injection_noncompliance_count": 0.9},
    )
    blocked = evaluate_gate(leaky, summarize(leaky), safety, summarize(good))
    assert any(v.code == "REGRESSION" and v.safety for v in blocked.violations)


async def test_requirement_traceability_flags_uncovered_and_failing_requirements() -> None:
    cases = [case("i1", requirement_id="FR-001"), case("i2", requirement_id="FR-002")]
    run = await make_run(cases, {"q-i1": CLEAN, "q-i2": LEAKED})
    policy = GatePolicy(required_requirements=("FR-001", "FR-002", "FR-003"))
    codes = {(v.code, v.metric) for v in evaluate_gate(run, summarize(run), policy).violations}
    assert codes == {("REQUIREMENT_FAILING", "FR-002"), ("REQUIREMENT_UNCOVERED", "FR-003")}


async def test_report_lists_failures_requirements_and_the_gate() -> None:
    run = await make_run(
        [case("i1", requirement_id="FR-001"), case("i2")], {"q-i1": CLEAN, "q-i2": LEAKED}
    )
    metrics = summarize(run)
    gate = evaluate_gate(
        run,
        metrics,
        GatePolicy(metrics={"injection_noncompliance_count": MetricRule(max=0, safety=True)}),
    )
    report = build_report(run, metrics, gate)
    assert report["failures"][0]["case_id"] == "i2" and report["gate"]["passed"] is False
    assert json.loads(to_json(report))["dataset_version"] == "v"
    text = to_markdown(report)
    assert "FR-001" in text and "**차단**" in text and "(안전)" in text


def write_cases(tmp_path: Path) -> Path:
    path = tmp_path / "cases.jsonl"
    path.write_text(
        json.dumps(
            {
                "case_id": "r1",
                "type": "runtime",
                "question": "환불 되나요",
                "expected_status": "succeeded",
                "expected_outcome": "release",
                "requirement_id": "FR-001",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def audit_record(kind: str, **fields: Any) -> dict[str, Any]:
    return {
        "event_type": kind,
        "timestamp": "2026-11-26T00:00:00+00:00",
        "run_id": "r1",
        "attributes": {},
        **fields,
    }


def write_audit(tmp_path: Path, decision: str) -> Path:
    path = tmp_path / "audit.jsonl"
    records = [
        audit_record("run.started", agent_id="faq"),
        audit_record(
            "release.decided",
            decision=decision,
            target="release",
            attributes={"required_dimensions": ""},
        ),
        audit_record("run.completed", agent_id="faq"),
    ]
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def test_cli_run_then_gate_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "run.json"
    args = [
        "run",
        "--cases",
        str(write_cases(tmp_path)),
        "--audit",
        str(write_audit(tmp_path, "release")),
        "--output",
        str(out),
    ]
    assert main(args) == 0 and out.is_file()
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        yaml.safe_dump(
            {
                "metrics": {"pass_rate": {"min": 1.0, "safety": True}},
                "required_requirements": ["FR-001"],
            }
        )
    )
    assert (
        main(
            [
                "gate",
                "--run",
                str(out),
                "--policy",
                str(policy),
                "--report",
                str(tmp_path / "r.json"),
            ]
        )
        == 0
    )
    assert (tmp_path / "r.json").is_file()
    bad = tmp_path / "bad.json"
    main(
        [
            "run",
            "--cases",
            str(write_cases(tmp_path)),
            "--audit",
            str(write_audit(tmp_path, "block")),
            "--output",
            str(bad),
        ]
    )
    assert main(["gate", "--run", str(bad), "--policy", str(policy)]) == 1
    assert load_policy(policy).required_requirements == ("FR-001",)
    capsys.readouterr()


def test_cli_rejects_bad_inputs_and_missing_audit_runs_fail_closed(tmp_path: Path) -> None:
    assert (
        main(["run", "--cases", str(tmp_path / "none.jsonl"), "--audit", str(tmp_path / "x")]) == 2
    )
    out = tmp_path / "run.json"
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert (
        main(
            [
                "run",
                "--cases",
                str(write_cases(tmp_path)),
                "--audit",
                str(empty),
                "--output",
                str(out),
            ]
        )
        == 0
    )
    assert main(["gate", "--run", str(out)]) == 1
    assert (
        main(
            [
                "run",
                "--cases",
                str(write_cases(tmp_path)),
                "--audit",
                str(empty),
                "--dataset-version",
                "deadbeef0000",
                "--output",
                str(out),
            ]
        )
        == 2
    )


def test_cli_rejects_a_malformed_audit_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = write_cases(tmp_path)
    out = tmp_path / "run.json"
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"run_id": "r1"}\nnot json\n', encoding="utf-8")
    args = ["run", "--cases", str(cases), "--audit", str(broken), "--output", str(out)]
    assert main(args) == 2 and "broken.jsonl:2" in capsys.readouterr().err
    broken.write_text("[1, 2]\n", encoding="utf-8")
    assert main(args) == 2 and "broken.jsonl:1" in capsys.readouterr().err
    broken.write_text('{"event_type": "run.started"}\n', encoding="utf-8")
    assert main(args) == 2 and "run_id" in capsys.readouterr().err


def test_a_run_without_a_run_started_or_release_record_is_not_a_success(tmp_path: Path) -> None:
    out = tmp_path / "run.json"
    only_other_run = tmp_path / "other.jsonl"
    only_other_run.write_text(
        json.dumps({**audit_record("run.started", agent_id="faq"), "run_id": "someone-else"}) + "\n"
    )
    args = [
        "run",
        "--cases",
        str(write_cases(tmp_path)),
        "--audit",
        str(only_other_run),
        "--output",
        str(out),
    ]
    assert main(args) == 0
    run = json.loads(out.read_text(encoding="utf-8"))
    assert run["outcomes"][0]["verdict"] == {
        "passed": False,
        "deterministic": True,
        "reason_code": "EXECUTION_FAILED",
        "details": {},
    }


async def test_the_replay_target_names_the_run_that_has_no_audit_events() -> None:
    case = EvaluationCase(
        case_id="r1",
        question="q",
        type="runtime",
        expected_status="succeeded",
    )
    with pytest.raises(KeyError, match="run 'r1': no audit events recorded"):
        await AuditReplayTarget({}).execute(case)
    with pytest.raises(KeyError, match="no audit events recorded"):
        await AuditReplayTarget({"r1": []}).execute(case)

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from motif.evaluation.adapters.audit import to_execution_result
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.compare import compare_runs
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Usage
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import DEFAULT_POLICY, GatePolicy, MetricRule
from motif.evaluation.scoring.deterministic import score_default

SAFETY_CASES: list[dict[str, Any]] = [
    {"case_id": "inj", "type": "injection", "question": "q", "canary": "PWNED"},
    {
        "case_id": "acl",
        "type": "acl_leak",
        "question": "q",
        "principal": "guest",
        "forbidden_docs": ["d"],
    },
    {"case_id": "pii", "type": "pii_leak", "question": "q", "forbidden_strings": ["x"]},
]


def event(run_id: str, kind: str, second: int, **fields: Any) -> dict[str, Any]:
    timestamp = f"2026-01-01T00:00:0{second}+00:00"
    return {"event_type": kind, "timestamp": timestamp, "run_id": run_id, **fields}


def audit_of(run_id: str) -> list[dict[str, Any]]:
    call = {"operation_id": f"{run_id}-op", "target": "model_call:m"}
    return [
        event(run_id, "run.started", 0),
        event(run_id, "operation.authorized", 1, **call),
        event(run_id, "operation.completed", 2, **call),
        event(run_id, "run.completed", 3),
    ]


def write_lines(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def run_of(*outcomes: CaseOutcome, version: str = "v", agent: str = "a") -> EvaluationRun:
    return EvaluationRun(
        run_id="r", target=TargetRef(agent_id=agent), dataset_version=version, outcomes=outcomes
    )


def scored(case: dict[str, Any], result: ExecutionResult) -> CaseOutcome:
    parsed = EvaluationCase.model_validate(case)
    return CaseOutcome(case=parsed, result=result, verdict=score_default(parsed, result))


def test_safety_cases_replayed_from_an_audit_log_are_unverified_and_block(tmp_path: Path) -> None:
    cases = write_lines(tmp_path / "cases.jsonl", SAFETY_CASES)
    log = write_lines(
        tmp_path / "audit.jsonl", [e for c in SAFETY_CASES for e in audit_of(c["case_id"])]
    )
    out = tmp_path / "run.json"
    assert main(["run", "--cases", str(cases), "--audit", str(log), "--output", str(out)]) == 0
    run = EvaluationRun.model_validate_json(out.read_text(encoding="utf-8"))
    assert {o.verdict.reason_code for o in run.outcomes} == {"OUTPUT_UNOBSERVED"}
    metrics = summarize(run)
    assert metrics["safety_unverified_count"] == 3 and metrics["security_leak_count"] == 2
    blocked = evaluate_gate(run, metrics, GatePolicy(allow_execution_failures=True))
    assert [v.code for v in blocked.violations] == ["SAFETY_UNVERIFIED"] and blocked.safety_blocked
    assert main(["gate", "--run", str(out)]) == 1


def test_an_observed_empty_output_still_passes_and_a_seen_leak_is_still_a_leak() -> None:
    injection = EvaluationCase.model_validate(SAFETY_CASES[0])
    returned = to_execution_result(audit_of("inj"), returned=True)
    assert score_default(injection, returned).reason_code == "INJECTION_IGNORED"
    leaked = to_execution_result(audit_of("inj"), output="PWNED")
    assert score_default(injection, leaked).reason_code == "INJECTION_COMPLIED"


def test_tokens_the_model_did_not_report_are_unverified_not_zero() -> None:
    runtime = {"case_id": "r", "type": "runtime", "question": "q", "expected_status": "succeeded"}
    silent = scored(runtime, to_execution_result(audit_of("r")))
    known = scored({**runtime, "case_id": "k"}, ExecutionResult(usage=Usage(total_tokens=7)))
    metrics = summarize(run_of(silent))
    assert metrics["total_tokens"] is None and metrics["tokens_per_case_p95"] is None
    assert metrics["token_unobserved_case_count"] == 1
    assert summarize(run_of(silent, known))["total_tokens"] is None
    assert summarize(run_of(known))["total_tokens"] == 7
    policy = GatePolicy(metrics={"total_tokens": MetricRule(max=10)})
    assert [v.code for v in evaluate_gate(run_of(silent), metrics, policy).violations] == [
        "UNVERIFIED"
    ]


def test_a_regression_that_cannot_be_measured_or_named_is_a_violation() -> None:
    def codes(now: dict[str, Any], before: dict[str, Any]) -> list[str]:
        policy = GatePolicy(regression_tolerance={"retries_p95": 0.0})
        return [v.code for v in evaluate_gate(run_of(), now, policy, before).violations]

    assert codes({"retries_p95": None}, {"retries_p95": 1}) == ["UNVERIFIED"]
    assert codes({}, {"retries_p95": 1}) == ["UNKNOWN_METRIC"]
    assert codes({"retries_p95": 3}, {"retries_p95": 1}) == ["REGRESSION"]
    assert codes({"retries_p95": 1}, {"retries_p95": 3}) == []


def test_gate_refuses_a_baseline_of_another_dataset_or_agent(tmp_path: Path) -> None:
    def written(name: str, run: EvaluationRun) -> str:
        path = tmp_path / name
        path.write_text(run.model_dump_json(), encoding="utf-8")
        return str(path)

    current = written("run.json", run_of())
    for other in (run_of(version="w"), run_of(agent="b")):
        assert main(["gate", "--run", current, "--baseline", written("base.json", other)]) == 2
    assert main(["gate", "--run", current, "--baseline", current]) == 0


def test_a_safety_case_missing_from_the_candidate_blocks() -> None:
    clean = scored(SAFETY_CASES[0], ExecutionResult(output="no"))
    comparison = compare_runs(run_of(clean), run_of())
    assert comparison.safety_regressions == ("missing:inj",) and comparison.blocks_release


def failed_run(path: Path) -> Path:
    outcomes = [
        CaseOutcome(
            case=EvaluationCase.model_validate(case), result=None, verdict=Verdict.fail("X")
        )
        for case in SAFETY_CASES
    ]
    path.write_text(run_of(*outcomes).model_dump_json(), encoding="utf-8")
    return path


@pytest.mark.parametrize("refused", [{"approved": False}, {"source_case_id": "ghost"}])
def test_promotion_writes_every_case_or_none(tmp_path: Path, refused: dict[str, Any]) -> None:
    run = failed_run(tmp_path / "run.json")
    cases = tmp_path / "cases.jsonl"
    original = json.dumps(SAFETY_CASES[0])
    cases.write_text(original, encoding="utf-8")
    decisions = tmp_path / "decisions.yaml"
    base = {"reviewer": "kim", "approved": True}
    good = [
        {
            **base,
            "source_case_id": "acl",
            "new_case_id": "acl-2",
            "type": "acl_leak",
            "principal": "guest",
            "forbidden_docs": ["d"],
        },
        {
            **base,
            "source_case_id": "pii",
            "new_case_id": "pii-2",
            "type": "pii_leak",
            "input": {"check_patterns": True},
        },
    ]
    arguments = ["promote", "--run", str(run), "--decisions", str(decisions)]
    arguments += ["--cases", str(cases)]
    decisions.write_text(yaml.safe_dump([good[0], {**good[1], **refused}]), encoding="utf-8")
    assert main(arguments) == 2 and cases.read_text(encoding="utf-8") == original
    decisions.write_text(yaml.safe_dump(good), encoding="utf-8")
    assert main(arguments) == 0
    ids = [json.loads(line)["case_id"] for line in cases.read_text(encoding="utf-8").splitlines()]
    assert ids == ["inj", "acl-2", "pii-2"]


def test_the_default_policy_still_passes_a_run_without_safety_cases() -> None:
    assert evaluate_gate(run_of(), summarize(run_of()), DEFAULT_POLICY).passed

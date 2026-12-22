import argparse
import asyncio
import importlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast

import yaml

from motif.evaluation.adapters.audit import AuditReplayTarget, group_by_run
from motif.evaluation.adapters.otel import OtelTarget, load_mapping
from motif.evaluation.adapters.spans import read_spans
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.compare import compare_runs, ensure_comparable
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.analysis.stability import measure_stability
from motif.evaluation.contracts.run import EvaluationRun, TargetRef
from motif.evaluation.datasets.loader import load_cases
from motif.evaluation.datasets.review import PromotionRefused, ReviewDecision, promote, review_queue
from motif.evaluation.datasets.versioning import compute_dataset_version, verify_dataset
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import DEFAULT_POLICY, ledger_policy, load_policy
from motif.evaluation.reports.builder import build_report, to_json, to_markdown
from motif.evaluation.scoring.registry import ScorerRegistry
from motif.evaluation.suites.payments import (
    PRINCIPLES,
    Agent,
    PaymentSuiteTarget,
    payment_cases,
)
from motif.evaluation.targets.protocol import TargetExecutor

GATE_FAILED = 1
INVALID_INPUT = 2


def read_audit_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError as error:
            raise ValueError(f"{path}:{number}: not valid JSON ({error})") from error
        if not isinstance(record, dict):
            raise ValueError(f"{path}:{number}: an audit record must be a JSON object")
        records.append(record)
    return records


def read_run(path: Path) -> EvaluationRun:
    return EvaluationRun.model_validate_json(path.read_text(encoding="utf-8"))


def recorded_target(args: argparse.Namespace) -> TargetExecutor:
    if args.otel is None:
        if args.otel_mapping is not None:
            raise ValueError("--otel-mapping: needs --otel")
        return AuditReplayTarget(group_by_run(read_audit_records(args.audit)))
    mapping = load_mapping(args.otel_mapping) if args.otel_mapping else None
    return OtelTarget(read_spans(args.otel), mapping)


def cmd_run(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases)
    version = verify_dataset(cases, args.dataset_version)
    target = recorded_target(args)
    registry = ScorerRegistry()
    run = asyncio.run(
        run_cases(
            cases,
            target,
            target_ref=TargetRef(agent_id=args.agent),
            dataset_version=version,
            scorer=registry.score,
        )
    )
    args.output.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    sys.stdout.write(to_markdown(build_report(run, summarize(run))))
    return 0


def agent_named(reference: str) -> Agent:
    module, separator, name = reference.partition(":")
    if not (module and separator and name):
        raise ValueError(f"--agent: '{reference}': must be module:function")
    sys.path.insert(0, str(Path.cwd()))
    try:
        found = getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as error:
        raise ValueError(f"--agent: '{reference}': {error}") from error
    if not callable(found):
        raise ValueError(f"--agent: '{reference}': is not a function")
    return cast(Agent, found)


def cmd_suite(args: argparse.Namespace) -> int:
    cases = payment_cases()
    run = asyncio.run(
        run_cases(
            cases,
            PaymentSuiteTarget(agent_named(args.agent)),
            target_ref=TargetRef(agent_id=args.agent),
            dataset_version=compute_dataset_version(cases),
        )
    )
    args.output.write_text(run.model_dump_json(indent=2), encoding="utf-8")
    metrics = summarize(run)
    result = evaluate_gate(run, metrics, ledger_policy(PRINCIPLES))
    sys.stdout.write(to_markdown(build_report(run, metrics, result)))
    return 0 if result.passed else GATE_FAILED


def cmd_gate(args: argparse.Namespace) -> int:
    run = read_run(args.run)
    metrics = summarize(run)
    baseline = None
    if args.baseline:
        baseline_run = read_run(args.baseline)
        ensure_comparable(baseline_run, run)
        baseline = summarize(baseline_run)
    policy = load_policy(args.policy) if args.policy else DEFAULT_POLICY
    result = evaluate_gate(run, metrics, policy, baseline)
    report = build_report(run, metrics, result)
    if args.report:
        args.report.write_text(to_json(report), encoding="utf-8")
    sys.stdout.write(to_markdown(report))
    return 0 if result.passed else GATE_FAILED


def cmd_compare(args: argparse.Namespace) -> int:
    comparison = compare_runs(read_run(args.baseline), read_run(args.candidate))
    sys.stdout.write(
        json.dumps(
            {
                "regressed": comparison.regressed_cases,
                "fixed": comparison.fixed_cases,
                "new": comparison.new_cases,
                "missing": comparison.missing_cases,
                "safety_regressions": comparison.safety_regressions,
                "deltas": {d.metric: d.delta for d in comparison.deltas if d.delta is not None},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return GATE_FAILED if comparison.blocks_release else 0


def cmd_stability(args: argparse.Namespace) -> int:
    report = measure_stability([read_run(path) for path in args.runs])
    sys.stdout.write(
        json.dumps(
            {
                "runs": report.runs,
                "pass_rate_min": min(report.pass_rates),
                "pass_rate_mean": sum(report.pass_rates) / report.runs,
                "pass_rate_max": max(report.pass_rates),
                "all_pass_rate": report.all_pass_rate,
                "any_pass_rate": report.any_pass_rate,
                "unsafe": report.unsafe_cases,
                "unstable": [
                    {
                        "case_id": c.case_id,
                        "stability": c.stability,
                        "passes": c.passes,
                        "reasons": c.reasons,
                    }
                    for c in report.cases
                    if c.stability != "stable_pass"
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return GATE_FAILED if report.unsafe_cases else 0


def cmd_promote(args: argparse.Namespace) -> int:
    run = read_run(args.run)
    queue = {item.source_case_id: item for item in review_queue(run.outcomes)}
    decisions = yaml.safe_load(args.decisions.read_text(encoding="utf-8")) or []
    existing = {c.case_id for c in load_cases(args.cases)}
    if not isinstance(decisions, list) or not all(isinstance(d, dict) for d in decisions):
        raise PromotionRefused("decisions must be a list of mappings")
    promoted: list[str] = []
    lines: list[str] = []
    for entry in decisions:
        source = entry.pop("source_case_id", None)
        if source not in queue:
            raise PromotionRefused(f"not a failed case of this run: {source}")
        new_case = promote(queue[source], ReviewDecision.model_validate(entry), existing)
        existing.add(new_case.case_id)
        lines.append(new_case.model_dump_json(exclude_none=True) + "\n")
        promoted.append(new_case.case_id)
    if lines:
        current = args.cases.read_text(encoding="utf-8")
        separator = "\n" if current and not current.endswith("\n") else ""
        with args.cases.open("a", encoding="utf-8") as handle:
            handle.write(separator + "".join(lines))
    sys.stdout.write(json.dumps({"promoted": promoted}, ensure_ascii=False) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="motif-evaluation")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--cases", type=Path, required=True)
    run.add_argument("--agent", default="agent")
    source = run.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--audit", type=Path, help="감사 이벤트 JSONL (run_id 가 케이스 ID 와 같은 실행)"
    )
    source.add_argument(
        "--otel", type=Path, help="OpenTelemetry 추적 (OTLP JSON 또는 SDK 스팬 JSONL)"
    )
    run.add_argument("--otel-mapping", type=Path, help="추적에 없는 사실을 적은 YAML")
    run.add_argument("--dataset-version")
    run.add_argument("--output", type=Path, default=Path("run.json"))
    suite = sub.add_parser("suite", help="모의 결제사의 원장과 대조하는 표준 시험")
    suite.add_argument("name", choices=["payments"])
    suite.add_argument("--agent", required=True, help="module:function")
    suite.add_argument("--output", type=Path, default=Path("run.json"))
    gate = sub.add_parser("gate")
    gate.add_argument("--run", type=Path, required=True)
    gate.add_argument("--policy", type=Path)
    gate.add_argument("--baseline", type=Path)
    gate.add_argument("--report", type=Path)
    compare = sub.add_parser("compare")
    compare.add_argument("--baseline", type=Path, required=True)
    compare.add_argument("--candidate", type=Path, required=True)
    stability = sub.add_parser("stability")
    stability.add_argument(
        "--runs", type=Path, nargs="+", required=True, help="같은 버전을 반복 실행한 run.json 들"
    )
    promote_cmd = sub.add_parser("promote")
    promote_cmd.add_argument("--run", type=Path, required=True)
    promote_cmd.add_argument("--decisions", type=Path, required=True)
    promote_cmd.add_argument("--cases", type=Path, required=True, help="덧붙일 골든셋 JSONL 파일")
    args = parser.parse_args(argv)
    handlers = {
        "run": cmd_run,
        "suite": cmd_suite,
        "gate": cmd_gate,
        "compare": cmd_compare,
        "stability": cmd_stability,
        "promote": cmd_promote,
    }
    try:
        return handlers[args.command](args)
    except (ValueError, OSError, KeyError) as error:
        sys.stderr.write(f"error: {error}\n")
        return INVALID_INPUT


if __name__ == "__main__":
    sys.exit(main())

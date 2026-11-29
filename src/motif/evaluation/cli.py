import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from motif.evaluation.adapters.motif_agent import AuditReplayTarget, group_by_run
from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.compare import ComparisonRefused, compare_runs
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.run import EvaluationRun, TargetRef
from motif.evaluation.datasets.loader import load_cases
from motif.evaluation.datasets.review import PromotionRefused, ReviewDecision, promote, review_queue
from motif.evaluation.datasets.versioning import DatasetVersionMismatch, verify_dataset
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import DEFAULT_POLICY, load_policy
from motif.evaluation.reports.builder import build_report, to_json, to_markdown
from motif.evaluation.scoring.registry import ScorerRegistry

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


def cmd_run(args: argparse.Namespace) -> int:
    cases = load_cases(args.cases)
    version = verify_dataset(cases, args.dataset_version)
    target = AuditReplayTarget(group_by_run(read_audit_records(args.audit)))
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


def cmd_gate(args: argparse.Namespace) -> int:
    run = EvaluationRun.model_validate_json(args.run.read_text(encoding="utf-8"))
    metrics = summarize(run)
    baseline = None
    if args.baseline:
        baseline = summarize(
            EvaluationRun.model_validate_json(args.baseline.read_text(encoding="utf-8"))
        )
    policy = load_policy(args.policy) if args.policy else DEFAULT_POLICY
    result = evaluate_gate(run, metrics, policy, baseline)
    report = build_report(run, metrics, result)
    if args.report:
        args.report.write_text(to_json(report), encoding="utf-8")
    sys.stdout.write(to_markdown(report))
    return 0 if result.passed else GATE_FAILED


def cmd_compare(args: argparse.Namespace) -> int:
    base = EvaluationRun.model_validate_json(args.baseline.read_text(encoding="utf-8"))
    candidate = EvaluationRun.model_validate_json(args.candidate.read_text(encoding="utf-8"))
    try:
        comparison = compare_runs(base, candidate)
    except ComparisonRefused as error:
        sys.stderr.write(f"error: {error}\n")
        return INVALID_INPUT
    sys.stdout.write(
        json.dumps(
            {
                "regressed": comparison.regressed_cases,
                "fixed": comparison.fixed_cases,
                "safety_regressions": comparison.safety_regressions,
                "deltas": {d.metric: d.delta for d in comparison.deltas if d.delta is not None},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    return GATE_FAILED if comparison.blocks_release else 0


def cmd_promote(args: argparse.Namespace) -> int:
    run = EvaluationRun.model_validate_json(args.run.read_text(encoding="utf-8"))
    queue = {item.source_case_id: item for item in review_queue(run.outcomes)}
    decisions = yaml.safe_load(args.decisions.read_text(encoding="utf-8")) or []
    existing = {c.case_id for c in load_cases(args.cases)}
    promoted: list[str] = []
    with args.cases.open("a", encoding="utf-8") as handle:
        for entry in decisions:
            source = entry.pop("source_case_id")
            new_case = promote(queue[source], ReviewDecision.model_validate(entry), existing)
            existing.add(new_case.case_id)
            handle.write(new_case.model_dump_json(exclude_none=True) + "\n")
            promoted.append(new_case.case_id)
    sys.stdout.write(json.dumps({"promoted": promoted}, ensure_ascii=False) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="motif-evaluation")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--cases", type=Path, required=True)
    run.add_argument("--agent", default="agent")
    run.add_argument(
        "--audit",
        type=Path,
        required=True,
        help="감사 이벤트 JSONL (run_id 가 케이스 ID 와 같은 실행)",
    )
    run.add_argument("--dataset-version")
    run.add_argument("--output", type=Path, default=Path("run.json"))
    gate = sub.add_parser("gate")
    gate.add_argument("--run", type=Path, required=True)
    gate.add_argument("--policy", type=Path)
    gate.add_argument("--baseline", type=Path)
    gate.add_argument("--report", type=Path)
    compare = sub.add_parser("compare")
    compare.add_argument("--baseline", type=Path, required=True)
    compare.add_argument("--candidate", type=Path, required=True)
    promote_cmd = sub.add_parser("promote")
    promote_cmd.add_argument("--run", type=Path, required=True)
    promote_cmd.add_argument("--decisions", type=Path, required=True)
    promote_cmd.add_argument("--cases", type=Path, required=True, help="덧붙일 골든셋 JSONL 파일")
    args = parser.parse_args(argv)
    handlers = {"run": cmd_run, "gate": cmd_gate, "compare": cmd_compare, "promote": cmd_promote}
    try:
        return handlers[args.command](args)
    except (ValueError, OSError, KeyError, DatasetVersionMismatch, PromotionRefused) as error:
        sys.stderr.write(f"error: {error}\n")
        return INVALID_INPUT


if __name__ == "__main__":
    sys.exit(main())

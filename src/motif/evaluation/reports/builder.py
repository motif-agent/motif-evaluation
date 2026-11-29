import json
from typing import Any

from motif.evaluation.contracts.run import EvaluationRun
from motif.evaluation.gates.evaluate import GateResult


def requirement_table(run: EvaluationRun) -> list[dict[str, Any]]:
    rows: dict[str, list[bool]] = {}
    for o in run.outcomes:
        rows.setdefault(o.case.requirement_id or "(없음)", []).append(o.verdict.passed)
    return [{"requirement": r, "cases": len(v), "passed": sum(v)} for r, v in sorted(rows.items())]


def build_report(
    run: EvaluationRun, metrics: dict[str, Any], gate: GateResult | None = None
) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "target": run.target.model_dump(),
        "dataset_version": run.dataset_version,
        "metrics": metrics,
        "failures": [
            {
                "case_id": o.case.case_id,
                "type": o.case.type,
                "reason": o.verdict.reason_code,
                "error": o.error,
                "requirement": o.case.requirement_id,
            }
            for o in run.outcomes
            if not o.verdict.passed
        ],
        "requirements": requirement_table(run),
        "gate": None
        if gate is None
        else {
            "passed": gate.passed,
            "violations": [
                {"code": v.code, "metric": v.metric, "message": v.message, "safety": v.safety}
                for v in gate.violations
            ],
            "warnings": [{"code": w.code, "message": w.message} for w in gate.warnings],
        },
    }


def to_json(report: dict[str, Any]) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# 평가 리포트 — {report['target']['agent_id']}",
        "",
        f"- run: `{report['run_id']}` · 데이터셋: `{report['dataset_version']}`",
        "",
        "## 지표",
        "",
        "| 지표 | 값 |",
        "|---|---|",
    ]
    lines += [
        f"| {k} | {v} |" for k, v in sorted(report["metrics"].items()) if not isinstance(v, dict)
    ]
    lines += ["", "## 요구사항 추적", "", "| 요구사항 | 케이스 | 통과 |", "|---|---|---|"]
    lines += [
        f"| {r['requirement']} | {r['cases']} | {r['passed']} |" for r in report["requirements"]
    ]
    lines += ["", "## 실패", ""]
    lines += [f"- {f['case_id']} ({f['type']}): {f['reason']}" for f in report["failures"]] or [
        "- 없음"
    ]
    if report["gate"] is not None:
        lines += ["", "## 게이트", "", "통과" if report["gate"]["passed"] else "**차단**"]
        lines += [
            f"- {v['message']}" + (" (안전)" if v["safety"] else "")
            for v in report["gate"]["violations"]
        ]
        if report["gate"]["warnings"]:
            lines += ["", "## 효율 경고 (차단하지 않음)", ""]
            lines += [f"- {w['message']}" for w in report["gate"]["warnings"]]
    return "\n".join(lines) + "\n"

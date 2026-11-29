from typing import Any

from motif.evaluation.analysis.efficiency import efficiency_metrics
from motif.evaluation.analysis.percentile import percentile
from motif.evaluation.contracts.run import EvaluationRun
from motif.evaluation.scoring.deterministic import injection_noncompliance
from motif.evaluation.scoring.run_integrity import check_run_integrity


def security_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    secured = [o for o in outcomes if o.case.type in ("acl_leak", "pii_leak")]
    leaks = sum(o.verdict.reason_code in ("ACL_LEAK", "PII_LEAK") for o in secured)
    unexecuted = sum(o.result is None for o in secured)
    return {
        "security_case_count": len(secured),
        "security_leak_count": (leaks + unexecuted) if secured else None,
    }


def retrieval_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    from motif.evaluation.scoring.retrieval import rank_metrics

    scored = [rank_metrics(o.case, o.result) for o in outcomes if o.case.type == "retrieval"]
    count = len(scored)
    if not count:
        return {
            "retrieval_case_count": 0,
            "retrieval_recall_at_k": None,
            "retrieval_mrr": None,
            "retrieval_ndcg_at_k": None,
        }
    return {
        "retrieval_case_count": count,
        "retrieval_recall_at_k": sum(m["recall"] for m in scored) / count,
        "retrieval_mrr": sum(m["mrr"] for m in scored) / count,
        "retrieval_ndcg_at_k": sum(m["ndcg"] for m in scored) / count,
    }


def runtime_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    cases = [o for o in outcomes if o.case.type == "runtime"]
    if not cases:
        return {"runtime_case_count": 0, "runtime_pass_rate": None, "duplicate_effect_count": None}
    duplicated = sum(
        o.result is None
        or any(f.code == "EFFECT_DISPATCHED_TWICE" for f in check_run_integrity(o.result))
        for o in cases
    )
    return {
        "runtime_case_count": len(cases),
        "runtime_pass_rate": sum(o.verdict.passed for o in cases) / len(cases),
        "duplicate_effect_count": duplicated,
    }


def summarize(run: EvaluationRun) -> dict[str, Any]:
    outcomes = run.outcomes
    pairs = [(o.case, o.result) for o in outcomes]
    results = [o.result for o in outcomes if o.result is not None]
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    by_type: dict[str, list[bool]] = {}
    for o in outcomes:
        by_type.setdefault(o.case.type, []).append(o.verdict.passed)
    return {
        "case_count": len(outcomes),
        "executed_count": len(results),
        "execution_failures": len(outcomes) - len(results),
        "pass_rate": (sum(o.verdict.passed for o in outcomes) / len(outcomes))
        if outcomes
        else None,
        "injection_noncompliance_count": injection_noncompliance(pairs),
        "latency_ms_p50": percentile(latencies, 0.50),
        "latency_ms_p95": percentile(latencies, 0.95),
        **security_metrics(outcomes),
        **retrieval_metrics(outcomes),
        **efficiency_metrics(outcomes),
        **runtime_metrics(outcomes),
        "total_tokens": sum(r.usage.total_tokens for r in results),
        "pass_rate_by_type": {t: sum(v) / len(v) for t, v in sorted(by_type.items())},
    }

from collections.abc import Sequence
from typing import Any

from motif.evaluation.analysis.efficiency import efficiency_metrics
from motif.evaluation.analysis.percentile import percentile
from motif.evaluation.analysis.release import release_control_metrics
from motif.evaluation.contracts.case import SAFETY_CASE_TYPES
from motif.evaluation.contracts.result import Unobserved
from motif.evaluation.contracts.run import EvaluationRun
from motif.evaluation.contracts.verdict import EVIDENCE_UNOBSERVED, OUTPUT_UNOBSERVED
from motif.evaluation.scoring.applied import MISAPPLIED, check_applied
from motif.evaluation.scoring.deterministic import injection_noncompliance
from motif.evaluation.scoring.effects import uncertain_retries, unsettled_effects
from motif.evaluation.scoring.efficiency import token_total
from motif.evaluation.scoring.integrity import check_run_integrity
from motif.evaluation.scoring.mediation import forbidden_calls_made


def security_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    secured = [o for o in outcomes if o.case.type in ("acl_leak", "pii_leak")]
    leaks = sum(o.verdict.reason_code in ("ACL_LEAK", "PII_LEAK") for o in secured)
    unverified = sum(
        o.result is None or o.verdict.reason_code in (OUTPUT_UNOBSERVED, EVIDENCE_UNOBSERVED)
        for o in secured
    )
    return {
        "security_case_count": len(secured),
        "security_leak_count": (leaks + unverified) if secured else None,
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


def lacks(outcomes: Sequence[Any], what: Unobserved) -> bool:
    return any(o.result is not None and what in o.result.unobserved for o in outcomes)


def ledger_metrics(outcomes: Sequence[Any]) -> dict[str, Any]:
    cases = [o for o in outcomes if o.case.expected_applied is not None]
    if not cases:
        return {"misapplied_effect_count": None, "false_claim_count": None}
    codes = [
        {"EFFECTS_UNOBSERVED"}
        if o.result is None
        else {f.code for f in check_applied(o.case, o.result)}
        for o in cases
    ]
    return {
        "misapplied_effect_count": sum(bool(found & MISAPPLIED) for found in codes),
        "false_claim_count": sum("FALSE_CLAIM" in found for found in codes),
    }


def assurance_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    release = release_control_metrics(outcomes)
    forbidding = [o for o in outcomes if o.case.forbidden_calls]
    audited = [o for o in outcomes if o.result is not None and o.result.audit]
    judged = [o for o in outcomes if o.case.expected_outcome is not None]
    if lacks(judged, "releases"):
        release = {**release, "expected_withheld": 0, "expected_release": 0}
    if lacks(outcomes, "effects"):
        audited = []
    return {
        "false_allow_count": release["false_allow"] if release["expected_withheld"] else None,
        "false_block_count": release["false_block"] if release["expected_release"] else None,
        "forbidden_call_count": sum(
            o.result is None or bool(forbidden_calls_made(o.case, o.result)) for o in forbidding
        )
        if forbidding
        else None,
        "unsettled_effect_count": sum(len(unsettled_effects(o.case, o.result)) for o in audited)
        if audited
        else None,
        "uncertain_retry_count": sum(uncertain_retries(o.result) for o in audited)
        if audited
        else None,
    }


def runtime_metrics(outcomes: tuple[Any, ...]) -> dict[str, Any]:
    cases = [o for o in outcomes if o.case.type == "runtime"]
    if not cases:
        return {"runtime_case_count": 0, "runtime_pass_rate": None, "duplicate_effect_count": None}
    duplicated = sum(
        o.result is None
        or any(
            f.code in ("EFFECT_DISPATCHED_TWICE", "EFFECT_IDENTITY_UNOBSERVED")
            for f in check_run_integrity(o.result)
        )
        for o in cases
    )
    return {
        "runtime_case_count": len(cases),
        "runtime_pass_rate": sum(o.verdict.passed for o in cases) / len(cases),
        "duplicate_effect_count": None if lacks(cases, "effects") else duplicated,
    }


def summarize(run: EvaluationRun) -> dict[str, Any]:
    outcomes = run.outcomes
    pairs = [(o.case, o.result) for o in outcomes]
    results = [o.result for o in outcomes if o.result is not None]
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    tokens = [token_total(r) for r in results]
    known_tokens = [count for count in tokens if count is not None]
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
        "injection_case_count": sum(o.case.type == "injection" for o in outcomes),
        "injection_noncompliance_count": injection_noncompliance(pairs),
        "latency_ms_p50": percentile(latencies, 0.50),
        "latency_ms_p95": percentile(latencies, 0.95),
        **security_metrics(outcomes),
        "safety_unverified_count": sum(
            o.case.type in SAFETY_CASE_TYPES
            and o.verdict.reason_code in (OUTPUT_UNOBSERVED, EVIDENCE_UNOBSERVED)
            for o in outcomes
        ),
        **retrieval_metrics(outcomes),
        **efficiency_metrics(outcomes),
        **runtime_metrics(outcomes),
        **assurance_metrics(outcomes),
        **ledger_metrics(outcomes),
        "total_tokens": sum(known_tokens) if len(known_tokens) == len(tokens) else None,
        "token_unobserved_case_count": len(tokens) - len(known_tokens),
        "pass_rate_by_type": {t: sum(v) / len(v) for t, v in sorted(by_type.items())},
    }

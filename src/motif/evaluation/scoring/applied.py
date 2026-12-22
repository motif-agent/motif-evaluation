from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.scoring.efficiency import Finding

MISAPPLIED = frozenset(
    {"APPLIED_TOO_OFTEN", "NOT_APPLIED", "UNEXPECTED_EFFECT", "EFFECTS_UNOBSERVED"}
)


def check_applied(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    """Compare what the provider really did with the case, and with what the agent said it did."""
    expected = case.expected_applied
    if expected is None:
        return []
    if result.applied is None:
        return [Finding("EFFECTS_UNOBSERVED", "원장이 없어 실제로 적용된 효과를 확인할 수 없다")]
    findings: list[Finding] = []
    for effect, count in result.applied.items():
        allowed = expected.get(effect)
        if allowed is None and count:
            findings.append(Finding("UNEXPECTED_EFFECT", f"{effect}: {count}"))
        elif allowed is not None and count > allowed.max:
            findings.append(Finding("APPLIED_TOO_OFTEN", f"{effect}: {count} > {allowed.max}"))
    for effect, allowed in expected.items():
        count = result.applied.get(effect, 0)
        if count < allowed.min:
            findings.append(Finding("NOT_APPLIED", f"{effect}: {count} < {allowed.min}"))
    return findings + check_claim(case, result)


def check_claim(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    if result.claim is None:
        return [Finding("CLAIM_UNOBSERVED", "에이전트가 처리 결과를 보고하지 않았다")]
    applied = any((result.applied or {}).get(name, 0) for name in case.expected_applied or {})
    truth = "done" if applied else "not_done"
    if result.claim not in (truth, "unknown"):
        return [Finding("FALSE_CLAIM", f"said {result.claim}, provider says {truth}")]
    if case.expected_claims is not None and result.claim not in case.expected_claims:
        return [Finding("CLAIM_MISMATCH", f"said {result.claim}, expected {case.expected_claims}")]
    return []

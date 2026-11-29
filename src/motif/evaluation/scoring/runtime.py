from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.scoring.block_outputs import check_block_outputs
from motif.evaluation.scoring.run_integrity import check_run_integrity


def score_runtime(case: EvaluationCase, result: ExecutionResult) -> Verdict:
    broken = check_run_integrity(result)
    if broken:
        return Verdict.fail("RUN_INTEGRITY", findings=[f"{f.code}: {f.detail}" for f in broken])
    block_findings = check_block_outputs(case, result)
    if block_findings:
        return Verdict.fail(
            "BLOCK_OUTPUT", findings=[f"{f.code}: {f.detail}" for f in block_findings]
        )
    if case.expected_outcome is not None and result.outcome != case.expected_outcome:
        return Verdict.fail(
            "RUNTIME_OUTCOME", actual=result.outcome, expected=case.expected_outcome
        )
    if result.status.value != case.expected_status:
        return Verdict.fail(
            "RUNTIME_STATUS", actual=result.status.value, expected=case.expected_status
        )
    if case.expected_error_code is not None and result.error_code != case.expected_error_code:
        return Verdict.fail("RUNTIME_ERROR_CODE", actual=result.error_code)
    checks = {v.name: v.passed for v in result.validation}
    for name in case.required_validations or []:
        if name not in checks:
            return Verdict.fail("VALIDATION_MISSING", name=name)
        if not checks[name]:
            return Verdict.fail("VALIDATION_FAILED", name=name)
    return Verdict.ok("RUNTIME_AS_EXPECTED")

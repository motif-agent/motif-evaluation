from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.scoring.blocks.equality import same_value
from motif.evaluation.scoring.efficiency import Finding, block_matches, block_steps


def check_block_outputs(case: EvaluationCase, result: ExecutionResult) -> list[Finding]:
    if not case.expected_block_outputs:
        return []
    if not result.audit:
        return [Finding("BLOCK_OUTPUT_UNOBSERVED", "감사 이벤트가 없어 블록 출력을 확인할 수 없다")]
    findings: list[Finding] = []
    for name, expected in case.expected_block_outputs.items():
        calls = [s for s in block_steps(result) if block_matches(name, s.name)]
        if not calls:
            findings.append(Finding("BLOCK_NOT_CALLED", name))
        elif not calls[-1].output_observed:
            findings.append(Finding("BLOCK_OUTPUT_UNOBSERVED", name))
        elif not same_value(calls[-1].output, expected):
            findings.append(Finding("BLOCK_OUTPUT_MISMATCH", name))
    return findings

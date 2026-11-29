import asyncio
import uuid
from collections.abc import Callable

from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.run import CaseOutcome, EvaluationRun, TargetRef
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.scoring.deterministic import score_default
from motif.evaluation.targets.protocol import TargetExecutor

Scorer = Callable[[EvaluationCase, ExecutionResult], Verdict]


async def run_case(
    case: EvaluationCase, target: TargetExecutor, scorer: Scorer, timeout_s: float | None
) -> CaseOutcome:
    try:
        async with asyncio.timeout(timeout_s):
            result = await target.execute(case)
    except Exception as error:
        return CaseOutcome(
            case=case,
            result=None,
            verdict=Verdict.fail("EXECUTION_FAILED"),
            error=type(error).__name__,
        )
    try:
        return CaseOutcome(case=case, result=result, verdict=scorer(case, result))
    except Exception as error:
        return CaseOutcome(
            case=case,
            result=result,
            verdict=Verdict.fail("SCORER_ERROR"),
            error=type(error).__name__,
        )


async def run_cases(
    cases: list[EvaluationCase],
    target: TargetExecutor,
    *,
    target_ref: TargetRef,
    dataset_version: str,
    scorer: Scorer = score_default,
    concurrency: int = 4,
    timeout_s: float | None = 60.0,
    run_id: str | None = None,
) -> EvaluationRun:
    semaphore = asyncio.Semaphore(concurrency)

    async def limited(case: EvaluationCase) -> CaseOutcome:
        async with semaphore:
            return await run_case(case, target, scorer, timeout_s)

    outcomes = await asyncio.gather(*(limited(case) for case in cases))
    return EvaluationRun(
        run_id=run_id or uuid.uuid4().hex,
        target=target_ref,
        dataset_version=dataset_version,
        outcomes=tuple(outcomes),
    )

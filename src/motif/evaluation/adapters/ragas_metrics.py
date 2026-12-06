import os

os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

from collections.abc import Mapping, Sequence  # noqa: E402
from typing import Any  # noqa: E402

from pydantic import BaseModel  # noqa: E402
from ragas.dataset_schema import SingleTurnSample  # noqa: E402
from ragas.llms.base import InstructorBaseRagasLLM  # noqa: E402
from ragas.metrics._context_precision import NonLLMContextPrecisionWithReference  # noqa: E402
from ragas.metrics._context_recall import NonLLMContextRecall  # noqa: E402
from ragas.metrics.collections import Faithfulness  # noqa: E402

from motif.evaluation.contracts.block import BlockOutcome  # noqa: E402
from motif.evaluation.contracts.case import EvaluationCase  # noqa: E402
from motif.evaluation.contracts.result import ExecutionResult  # noqa: E402
from motif.evaluation.scoring.package_metrics import (  # noqa: E402
    Judge,
    JudgeCalls,
    JudgeUnavailable,
    MetricInputs,
    MetricOutcome,
    MetricSpec,
    block_package_outcomes,
    package_outcomes,
    requiring,
)

PACKAGE = "ragas"
MODULE = "adapters/ragas_metrics.py"
PRECISION_EPSILON_DIGITS = 9


class InjectedRagasJudge(InstructorBaseRagasLLM):
    def __init__(self, calls: JudgeCalls) -> None:
        self._calls = calls

    def generate[Reply: BaseModel](self, prompt: str, response_model: type[Reply]) -> Reply:
        raise JudgeUnavailable(f"{MODULE}: generate: only the async judge is supported")

    async def agenerate[Reply: BaseModel](self, prompt: str, response_model: type[Reply]) -> Reply:
        return await self._calls.ask_for(prompt, response_model)


def context_sample(inputs: MetricInputs) -> SingleTurnSample:
    return SingleTurnSample(
        retrieved_contexts=list(inputs.contexts),
        reference_contexts=list(inputs.reference_contexts),
    )


async def non_llm_context_recall(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    return await NonLLMContextRecall().single_turn_ascore(context_sample(inputs))


async def non_llm_context_precision(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    score = await NonLLMContextPrecisionWithReference().single_turn_ascore(context_sample(inputs))
    return round(score, PRECISION_EPSILON_DIGITS) if isinstance(score, float) else score


async def faithfulness(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    measured = await Faithfulness(llm=InjectedRagasJudge(calls)).ascore(
        user_input=inputs.question,
        response=inputs.answer or "",
        retrieved_contexts=list(inputs.contexts),
    )
    return measured.value


RAGAS_SPECS = {
    spec.name: spec
    for spec in (
        MetricSpec(
            "non_llm_context_recall",
            True,
            0.5,
            requiring("contexts", "reference_contexts"),
            non_llm_context_recall,
        ),
        MetricSpec(
            "non_llm_context_precision",
            True,
            0.5,
            requiring("contexts", "reference_contexts"),
            non_llm_context_precision,
        ),
        MetricSpec("faithfulness", False, 0.5, requiring("answer", "contexts"), faithfulness),
    )
}
RAGAS_METRICS = tuple(RAGAS_SPECS)


async def ragas_outcomes(
    case: EvaluationCase,
    result: ExecutionResult,
    *,
    judge: Judge | None = None,
    metrics: Sequence[str] = RAGAS_METRICS,
    answer_path: str = "answer",
    thresholds: Mapping[str, float] | None = None,
) -> tuple[MetricOutcome, ...]:
    return await package_outcomes(
        PACKAGE,
        RAGAS_SPECS,
        case,
        result,
        metrics=metrics,
        judge=judge,
        answer_path=answer_path,
        thresholds=thresholds,
    )


RAGAS_BLOCK_METRICS = ("faithfulness",)


async def ragas_block_outcomes(
    outcome: BlockOutcome,
    *,
    judge: Judge | None = None,
    metrics: Sequence[str] = RAGAS_BLOCK_METRICS,
    question_path: str = "input",
    answer_path: str = "",
    contexts_path: str | None = None,
    thresholds: Mapping[str, float] | None = None,
) -> tuple[MetricOutcome, ...]:
    return await block_package_outcomes(
        PACKAGE,
        RAGAS_SPECS,
        outcome,
        metrics=metrics,
        judge=judge,
        question_path=question_path,
        answer_path=answer_path,
        contexts_path=contexts_path,
        thresholds=thresholds,
    )

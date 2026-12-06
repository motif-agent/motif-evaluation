import os

os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
os.environ.setdefault("DEEPEVAL_DISABLE_DOTENV", "1")

from collections.abc import Mapping, Sequence  # noqa: E402
from typing import Any, Final  # noqa: E402

from deepeval.metrics import (  # noqa: E402
    AnswerRelevancyMetric,
    FaithfulnessMetric,
    TaskCompletionMetric,
    ToolCorrectnessMetric,
)
from deepeval.metrics.base_metric import BaseMetric  # noqa: E402
from deepeval.models import DeepEvalBaseLLM  # noqa: E402
from deepeval.test_case import LLMTestCase, ToolCall  # noqa: E402
from pydantic import BaseModel  # noqa: E402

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

PACKAGE = "deepeval"
JUDGE_MODEL_NAME = "motif-evaluation-judge"
LLM_ONLY_MODE: Final = "llm"
MODULE = "adapters/deepeval_metrics.py"


class InjectedJudge(DeepEvalBaseLLM):
    def __init__(self, calls: JudgeCalls) -> None:
        self._calls = calls
        super().__init__(model=JUDGE_MODEL_NAME)

    def load_model(self, *args: Any, **kwargs: Any) -> "InjectedJudge":
        return self

    def generate(self, *args: Any, **kwargs: Any) -> str:
        raise JudgeUnavailable(f"{MODULE}: generate: only the async judge is supported")

    async def a_generate(
        self, prompt: str, schema: type[BaseModel] | None = None, **kwargs: Any
    ) -> Any:
        if schema is None:
            return await self._calls.ask(prompt)
        return await self._calls.ask_for(prompt, schema)

    def get_model_name(self, *args: Any, **kwargs: Any) -> str:
        return JUDGE_MODEL_NAME


def llm_test_case(inputs: MetricInputs) -> LLMTestCase:
    return LLMTestCase(
        input=inputs.question,
        actual_output=inputs.answer or "",
        retrieval_context=list(inputs.contexts) or None,
        tools_called=[ToolCall(name=name, input_parameters=None) for name in inputs.tools_called],
        expected_tools=[
            ToolCall(name=name, input_parameters=None) for name in inputs.expected_tools
        ],
    )


async def score_with(metric: BaseMetric, inputs: MetricInputs) -> Any:
    await metric.a_measure(llm_test_case(inputs), _show_indicator=False)
    return metric.score


async def tool_correctness(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    metric = ToolCorrectnessMetric(model=InjectedJudge(calls), eval_mode=LLM_ONLY_MODE)
    return await score_with(metric, inputs)


async def faithfulness(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    metric = FaithfulnessMetric(model=InjectedJudge(calls), eval_mode=LLM_ONLY_MODE)
    return await score_with(metric, inputs)


async def answer_relevancy(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    metric = AnswerRelevancyMetric(model=InjectedJudge(calls), eval_mode=LLM_ONLY_MODE)
    return await score_with(metric, inputs)


async def task_completion(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    metric = TaskCompletionMetric(model=InjectedJudge(calls), eval_mode=LLM_ONLY_MODE)
    return await score_with(metric, inputs)


DEEPEVAL_SPECS = {
    spec.name: spec
    for spec in (
        MetricSpec("tool_correctness", True, 1.0, requiring("expected_tools"), tool_correctness),
        MetricSpec("faithfulness", False, 0.5, requiring("answer", "contexts"), faithfulness),
        MetricSpec("answer_relevancy", False, 0.5, requiring("answer"), answer_relevancy),
        MetricSpec("task_completion", False, 0.5, requiring("answer"), task_completion),
    )
}
DEEPEVAL_METRICS = tuple(DEEPEVAL_SPECS)


async def deepeval_outcomes(
    case: EvaluationCase,
    result: ExecutionResult,
    *,
    judge: Judge | None = None,
    metrics: Sequence[str] = DEEPEVAL_METRICS,
    answer_path: str = "answer",
    thresholds: Mapping[str, float] | None = None,
) -> tuple[MetricOutcome, ...]:
    return await package_outcomes(
        PACKAGE,
        DEEPEVAL_SPECS,
        case,
        result,
        metrics=metrics,
        judge=judge,
        answer_path=answer_path,
        thresholds=thresholds,
    )


DEEPEVAL_BLOCK_METRICS = ("faithfulness", "answer_relevancy")


async def deepeval_block_outcomes(
    outcome: BlockOutcome,
    *,
    judge: Judge | None = None,
    metrics: Sequence[str] = DEEPEVAL_BLOCK_METRICS,
    question_path: str = "input",
    answer_path: str = "",
    contexts_path: str | None = None,
    thresholds: Mapping[str, float] | None = None,
) -> tuple[MetricOutcome, ...]:
    return await block_package_outcomes(
        PACKAGE,
        DEEPEVAL_SPECS,
        outcome,
        metrics=metrics,
        judge=judge,
        question_path=question_path,
        answer_path=answer_path,
        contexts_path=contexts_path,
        thresholds=thresholds,
    )

import json
import os
import socket
from typing import Any

import pytest

pytest.importorskip("motif.agent")
pytest.importorskip("deepeval")

from block_support import target_for
from collected_runs import (
    ANSWER_TEXT,
    CHECKED_BY_VERIFIER,
    SEARCH_ROUTE,
    collected_faq_run,
    faq_case,
)
from motif.agent.blocks.answer import answer
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest

from motif.evaluation.adapters.agent_base_runtime import as_documents, converted_arguments
from motif.evaluation.adapters.deepeval_metrics import (
    DEEPEVAL_METRICS,
    deepeval_block_outcomes,
    deepeval_outcomes,
)
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.package_metrics import (
    BELOW_THRESHOLD,
    INPUT_MISSING,
    JUDGE_FAILED,
    METRIC_PASSED,
    summarize_outcomes,
)

ANSWER_PATH = "reply.answer"
HALF_SUPPORTED = {
    "truths": ["환불은 7일 이내에 가능하다"],
    "claims": ["환불은 7일 이내에 가능하다", "환불은 언제나 무료다"],
    "statements": ["환불은 7일 이내에 가능하다", "날씨가 좋다"],
    "verdicts": [{"verdict": "yes"}, {"verdict": "no", "reason": "근거 없음"}],
    "reason": "절반만 근거가 있다",
    "task": "환불 가능 여부 답하기",
    "outcome": "7일 이내 가능하다고 답함",
    "verdict": 0.75,
}


class ScriptedJudge:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("tests/framework/test_deepeval_adapter.py: network: refused in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def by_metric(outcomes: Any) -> dict[str, Any]:
    return {o.metric: o.verdict for o in outcomes}


async def test_tool_correctness_is_scored_from_a_real_run_without_a_judge() -> None:
    assert "OPENAI_API_KEY" not in os.environ
    result = await collected_faq_run()
    (called,) = await deepeval_outcomes(
        faq_case(), result, metrics=["tool_correctness"], answer_path=ANSWER_PATH
    )
    assert (called.verdict.passed, called.verdict.reason_code) == (True, METRIC_PASSED)
    assert called.verdict.deterministic is True
    assert called.verdict.details == {"score": 1.0, "threshold": 1.0, "judge_calls": 0}
    wider = faq_case(expected_tool_calls=[{"name": SEARCH_ROUTE}, {"name": "invoke:orders.cancel"}])
    (partial,) = await deepeval_outcomes(wider, result, metrics=["tool_correctness"])
    assert (partial.verdict.reason_code, partial.verdict.details["score"]) == (BELOW_THRESHOLD, 0.5)
    unexpected = faq_case(expected_tool_calls=None)
    (missing,) = await deepeval_outcomes(unexpected, result, metrics=["tool_correctness"])
    assert (missing.verdict.passed, missing.verdict.reason_code) == (False, INPUT_MISSING)


async def test_judged_metrics_return_real_scores_from_a_scripted_judge() -> None:
    result = await collected_faq_run()
    judge = ScriptedJudge(json.dumps(HALF_SUPPORTED, ensure_ascii=False))
    outcomes = await deepeval_outcomes(faq_case(), result, judge=judge, answer_path=ANSWER_PATH)
    verdicts = by_metric(outcomes)
    assert list(verdicts) == list(DEEPEVAL_METRICS)
    assert {name: v.details.get("score") for name, v in verdicts.items()} == {
        "tool_correctness": 1.0,
        "faithfulness": 0.5,
        "answer_relevancy": 0.5,
        "task_completion": 0.75,
    }
    assert all(v.passed for v in verdicts.values())
    assert [v.deterministic for v in verdicts.values()] == [True, False, False, False]
    assert any(ANSWER_TEXT in prompt for prompt in judge.prompts)
    assert all(CHECKED_BY_VERIFIER not in prompt for prompt in judge.prompts)
    strict = await deepeval_outcomes(
        faq_case(),
        result,
        judge=judge,
        metrics=["faithfulness"],
        answer_path=ANSWER_PATH,
        thresholds={"faithfulness": 0.8},
    )
    assert by_metric(strict)["faithfulness"].reason_code == BELOW_THRESHOLD


async def test_a_judge_that_raises_or_returns_garbage_fails_every_judged_metric() -> None:
    async def raising(prompt: str) -> str:
        raise ConnectionError("model provider down")

    result = await collected_faq_run()
    judged = ["faithfulness", "answer_relevancy", "task_completion"]
    for judge in (
        raising,
        ScriptedJudge("확실히 좋은 답입니다"),
        ScriptedJudge('{"verdicts": "yes"}'),
    ):
        outcomes = await deepeval_outcomes(
            faq_case(), result, judge=judge, metrics=judged, answer_path=ANSWER_PATH
        )
        assert [(v.passed, v.reason_code) for v in by_metric(outcomes).values()] == [
            (False, JUDGE_FAILED)
        ] * 3


async def test_a_missing_answer_fails_without_asking_the_judge() -> None:
    result = await collected_faq_run()
    judge = ScriptedJudge(json.dumps(HALF_SUPPORTED))
    outcomes = await deepeval_outcomes(
        faq_case(), result, judge=judge, metrics=["faithfulness"], answer_path="answer"
    )
    assert by_metric(outcomes)["faithfulness"].reason_code == INPUT_MISSING
    assert judge.prompts == []


async def test_outcomes_over_many_runs_are_summarized() -> None:
    result = await collected_faq_run()
    judge = ScriptedJudge(json.dumps(HALF_SUPPORTED))
    outcomes = [
        *await deepeval_outcomes(
            faq_case(), result, judge=judge, metrics=["faithfulness"], answer_path=ANSWER_PATH
        ),
        *await deepeval_outcomes(
            faq_case(),
            result,
            judge=ScriptedJudge("?"),
            metrics=["faithfulness"],
            answer_path=ANSWER_PATH,
        ),
    ]
    assert summarize_outcomes(outcomes)["deepeval.faithfulness"] == {
        "count": 2,
        "scored_count": 1,
        "mean_score": 0.5,
        "pass_rate": 0.5,
        "failures": {JUDGE_FAILED: 1},
    }


async def answered_block_outcome() -> Any:
    async def reply(request: ModelRequest) -> dict[str, Any]:
        quote = {"evidence_id": "refund", "quote": "환불은 7일 이내에 가능합니다"}
        return {"text": ANSWER_TEXT, "claims": [{"text": "7일", "citations": [quote]}]}

    model = ModelProvider("answer-llm", reply)
    target = target_for(
        answer,
        [model],
        {"model": model},
        arguments=converted_arguments({"documents": as_documents}),
    )
    case = BlockCase(
        case_id="refund",
        arguments={
            "question": "환불 되나요",
            "documents": [{"id": "refund", "text": "환불은 7일 이내에 가능합니다."}],
        },
    )
    (outcome,) = await run_block_cases([case], target.execute)
    return outcome


async def test_a_block_outcome_is_judged_with_its_own_documents_as_context() -> None:
    outcome = await answered_block_outcome()
    assert outcome.error is None
    judge = ScriptedJudge(json.dumps(HALF_SUPPORTED, ensure_ascii=False))
    verdicts = by_metric(
        await deepeval_block_outcomes(
            outcome,
            judge=judge,
            question_path="question",
            answer_path="text",
            contexts_path="documents",
        )
    )
    assert {name: v.details.get("score") for name, v in verdicts.items()} == {
        "faithfulness": 0.5,
        "answer_relevancy": 0.5,
    }
    assert any("환불은 7일 이내에 가능합니다." in prompt for prompt in judge.prompts)
    without_context = by_metric(
        await deepeval_block_outcomes(
            outcome, judge=judge, question_path="question", answer_path="text"
        )
    )
    assert without_context["faithfulness"].reason_code == INPUT_MISSING
    assert without_context["answer_relevancy"].passed
    failed = outcome.model_copy(update={"error": "AnswerInvalid"})
    (refused,) = await deepeval_block_outcomes(
        failed,
        judge=judge,
        metrics=["answer_relevancy"],
        question_path="question",
        answer_path="text",
    )
    assert refused.verdict.reason_code == INPUT_MISSING

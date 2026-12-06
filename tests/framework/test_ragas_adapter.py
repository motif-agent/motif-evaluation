import json
import os
import socket
from typing import Any

import pytest

pytest.importorskip("motif.agent")
pytest.importorskip("ragas")

from block_support import target_for
from collected_runs import ANSWER_TEXT, CHECKED_BY_VERIFIER, collected_faq_run, faq_case
from motif.agent.blocks.generate import generate
from motif.agent.blocks.repository.model import ModelProvider, ModelRequest

from motif.evaluation.adapters.ragas_metrics import (
    RAGAS_METRICS,
    ragas_block_outcomes,
    ragas_outcomes,
)
from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.package_metrics import (
    BELOW_THRESHOLD,
    INPUT_MISSING,
    JUDGE_FAILED,
    METRIC_PASSED,
    SCORE_MISSING,
)

ANSWER_PATH = "reply.answer"
NLI_PROMPT_START = "Your task is to judge the faithfulness"
STATEMENTS = {"statements": ["환불은 7일 이내에 가능하다", "환불은 언제나 무료다"]}
NLI_VERDICTS = {
    "statements": [
        {"statement": "환불은 7일 이내에 가능하다", "reason": "근거 있음", "verdict": 1},
        {"statement": "환불은 언제나 무료다", "reason": "근거 없음", "verdict": 0},
    ]
}


class ScriptedJudge:
    def __init__(self, statements: dict[str, Any], verdicts: dict[str, Any]) -> None:
        self.statements = statements
        self.verdicts = verdicts
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        reply = self.verdicts if prompt.startswith(NLI_PROMPT_START) else self.statements
        return json.dumps(reply, ensure_ascii=False)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("tests/framework/test_ragas_adapter.py: network: refused in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def by_metric(outcomes: Any) -> dict[str, Any]:
    return {o.metric: o.verdict for o in outcomes}


async def test_non_llm_context_metrics_score_a_real_run_exactly_without_a_judge() -> None:
    assert "OPENAI_API_KEY" not in os.environ
    result = await collected_faq_run()
    metrics = ["non_llm_context_recall", "non_llm_context_precision"]
    verdicts = by_metric(await ragas_outcomes(faq_case(), result, metrics=metrics))
    recall, precision = verdicts["non_llm_context_recall"], verdicts["non_llm_context_precision"]
    assert recall.details == {"score": 0.5, "threshold": 0.5, "judge_calls": 0}
    assert precision.details == {"score": 0.5, "threshold": 0.5, "judge_calls": 0}
    assert (recall.reason_code, precision.reason_code) == (METRIC_PASSED, METRIC_PASSED)
    assert recall.deterministic and precision.deterministic
    covered = faq_case(reference_contexts=[ANSWER_TEXT])
    full = by_metric(await ragas_outcomes(covered, result, metrics=metrics))
    assert full["non_llm_context_recall"].details["score"] == 1.0
    strict = by_metric(
        await ragas_outcomes(
            faq_case(), result, metrics=metrics, thresholds={"non_llm_context_recall": 0.6}
        )
    )
    assert strict["non_llm_context_recall"].reason_code == BELOW_THRESHOLD


async def test_faithfulness_returns_a_real_score_from_a_scripted_judge() -> None:
    result = await collected_faq_run()
    judge = ScriptedJudge(STATEMENTS, NLI_VERDICTS)
    outcomes = await ragas_outcomes(faq_case(), result, judge=judge, answer_path=ANSWER_PATH)
    verdicts = by_metric(outcomes)
    assert list(verdicts) == list(RAGAS_METRICS)
    faithful = verdicts["faithfulness"]
    assert (faithful.passed, faithful.deterministic) == (True, False)
    assert faithful.details == {"score": 0.5, "threshold": 0.5, "judge_calls": 2}
    assert any(ANSWER_TEXT in prompt for prompt in judge.prompts)
    assert all(CHECKED_BY_VERIFIER not in prompt for prompt in judge.prompts)


async def test_a_failing_judge_or_an_empty_judgement_never_passes() -> None:
    async def raising(prompt: str) -> str:
        raise ConnectionError("model provider down")

    result = await collected_faq_run()
    cases = [
        (raising, JUDGE_FAILED),
        (ScriptedJudge({"statements": "없음"}, NLI_VERDICTS), JUDGE_FAILED),
        (ScriptedJudge(STATEMENTS, {"answer": "모두 충실함"}), JUDGE_FAILED),
        (ScriptedJudge({"statements": []}, NLI_VERDICTS), SCORE_MISSING),
    ]
    for judge, reason in cases:
        (outcome,) = await ragas_outcomes(
            faq_case(), result, judge=judge, metrics=["faithfulness"], answer_path=ANSWER_PATH
        )
        assert (outcome.verdict.passed, outcome.verdict.reason_code) == (False, reason)


async def test_missing_references_fail_as_missing_input() -> None:
    result = await collected_faq_run()
    unreferenced = faq_case(reference_contexts=None)
    outcomes = await ragas_outcomes(unreferenced, result, metrics=["non_llm_context_recall"])
    assert [(o.verdict.passed, o.verdict.reason_code) for o in outcomes] == [(False, INPUT_MISSING)]


async def test_ragas_faithfulness_judges_a_generate_block_against_its_input_documents() -> None:
    docs = ["환불은 7일 이내에 가능합니다."]
    payload = {"q": "환불 되나요", "docs": docs}

    async def write(request: ModelRequest) -> dict[str, Any]:
        return {"text": ANSWER_TEXT}

    model = ModelProvider("answer-llm", write)
    target = target_for(generate, [model], {"model": model, "prompt": "근거로 답하라"})
    case = BlockCase(case_id="refund", arguments={"input": payload})
    (outcome,) = await run_block_cases([case], target.execute)
    assert outcome.output == ANSWER_TEXT
    judge = ScriptedJudge(STATEMENTS, NLI_VERDICTS)
    (judged,) = await ragas_block_outcomes(outcome, judge=judge, contexts_path="input.docs")
    assert (judged.metric, judged.verdict.details["score"]) == ("faithfulness", 0.5)
    assert any(docs[0] in prompt for prompt in judge.prompts)

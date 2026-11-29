import math
from typing import Any

import pytest

from motif.evaluation.adapters.motif_agent import to_execution_result
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import EvidenceView, ExecutionResult, StepSummary
from motif.evaluation.scoring.package_metrics import (
    BELOW_THRESHOLD,
    INPUT_MISSING,
    JUDGE_FAILED,
    METRIC_FAILED,
    METRIC_PASSED,
    SCORE_INVALID,
    SCORE_MISSING,
    JudgeCalls,
    MetricInputs,
    MetricSpec,
    answer_at,
    metric_inputs,
    package_outcomes,
    requiring,
    summarize_outcomes,
)

SEARCH = "invoke:faq.search"
STAMP = "2026-11-26T00:00:0{}+00:00"


def operation(
    event_type: str, operation_id: str, second: int, parent: str | None = None
) -> dict[str, Any]:
    record = {
        "event_type": event_type,
        "timestamp": STAMP.format(second),
        "run_id": "run-1",
        "operation_id": operation_id,
        "target": SEARCH,
    }
    return record if parent is None else {**record, "parent_operation_id": parent}


def search_events() -> list[dict[str, Any]]:
    return [
        operation("operation.authorized", "op-1", 0),
        operation("operation.completed", "op-1", 1),
        operation("operation.authorized", "op-2", 2),
        operation("operation.completed", "op-2", 3),
        {
            "event_type": "verification.completed",
            "timestamp": STAMP.format(5),
            "run_id": "run-1",
            "operation_id": "verify-1",
            "target": "answer.grounded",
            "decision": "pass",
        },
        operation("operation.authorized", "op-3", 4, parent="verify-1"),
        operation("operation.completed", "op-3", 4, parent="verify-1"),
        operation("operation.authorized", "op-4", 6),
        operation("operation.completed", "op-4", 7),
    ]


RESPONSES = {
    "op-1": b'{"documents": [{"id": "a", "text": "first", "score": 1}, {"id": "", "text": "x"}]}',
    "op-2": b'{"documents": [{"id": "b", "text": "second"}, "junk", {"id": "c"}]}',
    "op-3": b'{"documents": [{"id": "v", "text": "verifier only"}]}',
    "op-4": b"not json",
}


def test_search_responses_become_retrieval_evidence_in_call_order() -> None:
    result = to_execution_result(search_events(), responses=RESPONSES)
    assert [(e.kind, e.id, e.doc_id, e.text, e.score) for e in result.evidence] == [
        ("retrieval", "a", "a", "first", 1.0),
        ("retrieval", "b", "b", "second", None),
    ]
    assert to_execution_result(search_events()).evidence == ()
    dumped = " ".join(view.model_dump_json() for view in result.audit)
    assert "first" not in dumped and "second" not in dumped


def answerable_case(**fields: Any) -> EvaluationCase:
    base: dict[str, Any] = {
        "case_id": "c1",
        "question": "환불 되나요",
        "type": "runtime",
        "expected_status": "succeeded",
        "reference_contexts": ["환불은 7일 이내"],
    }
    return EvaluationCase.model_validate({**base, **fields})


def run_with_answer(output: Any) -> ExecutionResult:
    return ExecutionResult(
        output=output,
        evidence=(EvidenceView(id="d1", text="환불은 7일 이내에 가능합니다."),),
        steps=(
            StepSummary(type="block", name="retrieve", operation_id="b1"),
            StepSummary(type="tool", name=SEARCH, operation_id="o1", parent_operation_id="b1"),
            StepSummary(type="llm", name="model_call:a.complete", operation_id="o2"),
            StepSummary(type="verification", name="answer.grounded", operation_id="v1"),
            StepSummary(type="llm", name="model_call:judge.complete", parent_operation_id="v1"),
        ),
    )


def test_inputs_come_from_the_case_and_the_result() -> None:
    case = answerable_case(expected_tool_calls=[{"name": SEARCH}])
    inputs = metric_inputs(case, run_with_answer({"reply": {"answer": "7일 이내"}}), "reply.answer")
    assert inputs == MetricInputs(
        question="환불 되나요",
        answer="7일 이내",
        contexts=("환불은 7일 이내에 가능합니다.",),
        tools_called=(SEARCH, "model_call:a.complete"),
        expected_tools=(SEARCH,),
        reference_contexts=("환불은 7일 이내",),
    )
    assert metric_inputs(answerable_case(), run_with_answer(None), "").expected_tools == ()


@pytest.mark.parametrize(
    ("output", "path", "expected"),
    [
        ({"answer": "yes"}, "answer", "yes"),
        ({"a": {"b": "deep"}}, "a.b", "deep"),
        ("plain", "", "plain"),
        ({"answer": 3}, "answer", None),
        ({"answer": "  "}, "answer", None),
        ({"other": "x"}, "answer", None),
        (None, "answer", None),
    ],
)
def test_the_answer_is_read_by_a_dotted_path(output: Any, path: str, expected: str | None) -> None:
    assert answer_at(output, path) == expected


async def scored(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    return float(await calls.ask("score?"))


async def asks_for_json(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    reply = await calls.ask_for("score?", EvidenceView)
    return reply.score


async def constant(value: Any) -> Any:
    return value


def returning(value: Any) -> Any:
    async def measure(inputs: MetricInputs, calls: JudgeCalls) -> Any:
        return await constant(value)

    return measure


async def broken(inputs: MetricInputs, calls: JudgeCalls) -> Any:
    raise RuntimeError("package bug")


def specs(*entries: MetricSpec) -> dict[str, MetricSpec]:
    return {spec.name: spec for spec in entries}


def judge_says(reply: str) -> Any:
    async def judge(prompt: str) -> str:
        return reply

    return judge


async def outcome(
    spec: MetricSpec, judge: Any = None, threshold: float | None = None, output: Any = None
) -> Any:
    thresholds = None if threshold is None else {spec.name: threshold}
    result = run_with_answer({"answer": "답"} if output is None else output)
    (single,) = await package_outcomes(
        "pkg",
        specs(spec),
        answerable_case(),
        result,
        metrics=[spec.name],
        judge=judge,
        answer_path="answer",
        thresholds=thresholds,
    )
    return single.verdict


async def test_a_score_at_the_threshold_passes_and_just_below_fails() -> None:
    spec = MetricSpec("m", False, 0.5, requiring("answer"), scored)
    passed = await outcome(spec, judge_says("0.7"), threshold=0.7)
    assert (passed.passed, passed.reason_code, passed.deterministic) == (True, METRIC_PASSED, False)
    assert passed.details == {"score": 0.7, "threshold": 0.7, "judge_calls": 1}
    below = await outcome(spec, judge_says("0.6999"), threshold=0.7)
    assert (below.passed, below.reason_code) == (False, BELOW_THRESHOLD)
    default = await outcome(spec, judge_says("0.5"))
    assert default.passed and default.details["threshold"] == 0.5


async def test_a_judge_that_raises_or_returns_garbage_never_passes() -> None:
    async def raising(prompt: str) -> str:
        raise TimeoutError("slow")

    spec = MetricSpec("m", False, 0.0, requiring(), asks_for_json)
    for judge in (raising, judge_says("not json"), judge_says('{"id": 1}')):
        verdict = await outcome(spec, judge)
        assert (verdict.passed, verdict.reason_code) == (False, JUDGE_FAILED)


async def test_a_judge_failure_swallowed_by_the_package_still_fails() -> None:
    async def swallowing(inputs: MetricInputs, calls: JudgeCalls) -> Any:
        try:
            await calls.ask("score?")
        except TimeoutError:
            return 1.0
        return 1.0

    async def raising(prompt: str) -> str:
        raise TimeoutError("slow")

    spec = MetricSpec("m", False, 0.0, requiring(), swallowing)
    verdict = await outcome(spec, raising)
    assert (verdict.passed, verdict.reason_code) == (False, JUDGE_FAILED)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (None, SCORE_MISSING),
        (math.nan, SCORE_MISSING),
        (1.5, SCORE_INVALID),
        (-0.1, SCORE_INVALID),
        ("1", SCORE_INVALID),
        (True, SCORE_INVALID),
    ],
)
async def test_a_missing_or_invalid_score_never_passes(raw: Any, reason: str) -> None:
    verdict = await outcome(MetricSpec("m", True, 0.0, requiring(), returning(raw)))
    assert (verdict.passed, verdict.reason_code, verdict.deterministic) == (False, reason, True)


async def test_a_package_exception_and_missing_inputs_never_pass() -> None:
    failed = await outcome(MetricSpec("m", True, 0.0, requiring(), broken))
    assert (failed.passed, failed.reason_code, failed.details["error"]) == (
        False,
        METRIC_FAILED,
        "RuntimeError",
    )
    missing = await outcome(
        MetricSpec("m", True, 0.0, requiring("answer", "contexts"), returning(1.0)), output={"x": 1}
    )
    assert (missing.passed, missing.reason_code, missing.details["missing"]) == (
        False,
        INPUT_MISSING,
        ["answer"],
    )


async def test_a_deterministic_metric_never_reaches_the_judge() -> None:
    asked: list[str] = []

    async def judge(prompt: str) -> str:
        asked.append(prompt)
        return "1.0"

    verdict = await outcome(MetricSpec("m", True, 0.0, requiring(), scored), judge)
    assert (verdict.passed, verdict.reason_code, asked) == (False, JUDGE_FAILED, [])


async def test_configuration_errors_are_raised_before_scoring() -> None:
    spec = MetricSpec("m", False, 0.5, requiring(), scored)
    with pytest.raises(ValueError, match="judge: required"):
        await outcome(spec)
    with pytest.raises(ValueError, match="unknown metric"):
        await package_outcomes(
            "pkg",
            specs(spec),
            answerable_case(),
            run_with_answer(None),
            metrics=["x"],
            judge=None,
            answer_path="",
            thresholds=None,
        )
    with pytest.raises(ValueError, match="between 0 and 1"):
        await outcome(spec, judge_says("1"), threshold=1.5)


async def test_outcomes_are_summarized_per_package_metric() -> None:
    spec = MetricSpec("m", True, 0.5, requiring(), scored)
    good = MetricSpec("m", True, 0.5, requiring(), returning(0.9))
    low = MetricSpec("m", True, 0.5, requiring(), returning(0.3))
    nan = MetricSpec("m", True, 0.5, requiring(), returning(math.nan))
    outcomes = []
    for entry in (good, low, nan, spec):
        outcomes += await package_outcomes(
            "pkg",
            specs(entry),
            answerable_case(),
            run_with_answer({"answer": "a"}),
            metrics=["m"],
            judge=None,
            answer_path="answer",
            thresholds=None,
        )
    assert summarize_outcomes(outcomes) == {
        "pkg.m": {
            "count": 4,
            "scored_count": 2,
            "mean_score": pytest.approx(0.6),
            "pass_rate": 0.25,
            "failures": {BELOW_THRESHOLD: 1, JUDGE_FAILED: 1, SCORE_MISSING: 1},
        }
    }

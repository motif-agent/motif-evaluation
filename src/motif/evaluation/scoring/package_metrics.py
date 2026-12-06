import json
import math
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ValidationError

from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult
from motif.evaluation.contracts.verdict import Verdict
from motif.evaluation.scoring.efficiency import verification_ids

Judge = Callable[[str], Awaitable[str]]

METRIC_PASSED = "METRIC_PASSED"
BELOW_THRESHOLD = "BELOW_THRESHOLD"
INPUT_MISSING = "INPUT_MISSING"
JUDGE_FAILED = "JUDGE_FAILED"
METRIC_FAILED = "METRIC_FAILED"
SCORE_MISSING = "SCORE_MISSING"
SCORE_INVALID = "SCORE_INVALID"
AGENT_CALL_TYPES = ("tool", "llm")
DETAIL_LIMIT = 300
MODULE = "scoring/package_metrics.py"


@dataclass(frozen=True)
class MetricInputs:
    question: str
    answer: str | None
    contexts: tuple[str, ...]
    tools_called: tuple[str, ...]
    expected_tools: tuple[str, ...]
    reference_contexts: tuple[str, ...]


ABSENT = object()


def value_at(value: Any, path: str) -> Any:
    for key in path.split(".") if path else ():
        if not isinstance(value, Mapping) or key not in value:
            return ABSENT
        value = value[key]
    return value


def answer_at(output: Any, path: str) -> str | None:
    value = value_at(output, path)
    return value if isinstance(value, str) and value.strip() else None


def agent_call_names(result: ExecutionResult) -> tuple[str, ...]:
    excluded = verification_ids(result)
    return tuple(
        s.name
        for s in result.steps
        if s.type in AGENT_CALL_TYPES and s.parent_operation_id not in excluded
    )


def expected_tool_names(case: EvaluationCase) -> tuple[str, ...]:
    return tuple(call.name for call in case.expected_tool_calls or ())


def metric_inputs(case: EvaluationCase, result: ExecutionResult, answer_path: str) -> MetricInputs:
    return MetricInputs(
        question=case.question,
        answer=answer_at(result.output, answer_path),
        contexts=tuple(e.text for e in result.evidence if e.kind == "retrieval" and e.text),
        tools_called=agent_call_names(result),
        expected_tools=expected_tool_names(case),
        reference_contexts=tuple(text for text in case.reference_contexts or () if text),
    )


def argument_text(outcome: BlockOutcome, path: str) -> str:
    value = value_at(outcome.case.arguments, path)
    if value is ABSENT or value is None:
        raise ValueError(
            f"{MODULE}: question_path: case '{outcome.case.case_id}' has no argument at '{path}'"
        )
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text


def context_texts(outcome: BlockOutcome, path: str | None) -> tuple[str, ...]:
    if path is None:
        return ()
    value = value_at(outcome.case.arguments, path)
    if not isinstance(value, list):
        raise ValueError(
            f"{MODULE}: contexts_path: case '{outcome.case.case_id}' needs a list at '{path}'"
        )
    texts: list[str] = []
    for item in value:
        text = item.get("text") if isinstance(item, Mapping) else item
        if not isinstance(text, str):
            raise ValueError(
                f"{MODULE}: contexts_path: case '{outcome.case.case_id}': each context must be "
                "a string or an object with 'text'"
            )
        if text.strip():
            texts.append(text)
    return tuple(texts)


def block_metric_inputs(
    outcome: BlockOutcome,
    *,
    question_path: str,
    answer_path: str,
    contexts_path: str | None,
) -> MetricInputs:
    return MetricInputs(
        question=argument_text(outcome, question_path),
        answer=None if outcome.error is not None else answer_at(outcome.output, answer_path),
        contexts=context_texts(outcome, contexts_path),
        tools_called=(),
        expected_tools=(),
        reference_contexts=(),
    )


class JudgeReplyInvalid(ValueError):
    pass


class JudgeUnavailable(RuntimeError):
    pass


def reply_as[Reply: BaseModel](reply_type: type[Reply], reply: str) -> Reply:
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        raise JudgeReplyInvalid(f"{MODULE}: judge reply: no JSON object")
    try:
        return reply_type.model_validate_json(reply[start : end + 1])
    except ValidationError as error:
        raise JudgeReplyInvalid(
            f"{MODULE}: judge reply: does not match {reply_type.__name__}"
        ) from error


class JudgeCalls:
    def __init__(self, judge: Judge | None) -> None:
        self._judge = judge
        self.failure: str | None = None
        self.count = 0

    async def ask(self, prompt: str) -> str:
        self.count += 1
        if self._judge is None:
            self.failure = "judge not supplied"
            raise JudgeUnavailable(f"{MODULE}: judge: not supplied for this metric")
        try:
            reply = await self._judge(prompt)
        except Exception as error:
            self.failure = f"judge raised {type(error).__name__}"
            raise
        if not isinstance(reply, str):
            self.failure = "judge returned a non-string reply"
            raise JudgeReplyInvalid(f"{MODULE}: judge reply: must be a string")
        return reply

    async def ask_for[Reply: BaseModel](self, prompt: str, reply_type: type[Reply]) -> Reply:
        reply = await self.ask(prompt)
        try:
            return reply_as(reply_type, reply)
        except JudgeReplyInvalid:
            self.failure = f"judge reply does not match {reply_type.__name__}"
            raise


Measure = Callable[[MetricInputs, JudgeCalls], Awaitable[Any]]
Missing = Callable[[MetricInputs], tuple[str, ...]]


def requiring(*fields: str) -> Missing:
    def missing(inputs: MetricInputs) -> tuple[str, ...]:
        return tuple(name for name in fields if not getattr(inputs, name))

    return missing


@dataclass(frozen=True)
class MetricSpec:
    name: str
    deterministic: bool
    default_threshold: float
    missing: Missing
    measure: Measure


@dataclass(frozen=True)
class MetricOutcome:
    case_id: str
    package: str
    metric: str
    verdict: Verdict

    @property
    def key(self) -> str:
        return f"{self.package}.{self.metric}"


def score_of(raw: Any) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return None
    return float(raw)


def scored_verdict(raw: Any, threshold: float, *, deterministic: bool, **details: Any) -> Verdict:
    details["threshold"] = threshold
    score = score_of(raw)
    if raw is None or (score is not None and math.isnan(score)):
        return Verdict.fail(SCORE_MISSING, deterministic=deterministic, **details)
    if score is None or not 0.0 <= score <= 1.0:
        return Verdict.fail(
            SCORE_INVALID,
            deterministic=deterministic,
            raw_score=repr(raw)[:DETAIL_LIMIT],
            **details,
        )
    if score >= threshold:
        return Verdict.ok(METRIC_PASSED, deterministic=deterministic, score=score, **details)
    return Verdict.fail(BELOW_THRESHOLD, deterministic=deterministic, score=score, **details)


def checked_threshold(metric: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= value <= 1.0:
        raise ValueError(f"{MODULE}: thresholds.{metric}: must be a number between 0 and 1")
    return float(value)


def selected_specs(
    specs: Mapping[str, MetricSpec],
    metrics: Sequence[str],
    judge: Judge | None,
    thresholds: Mapping[str, float],
) -> list[tuple[MetricSpec, float]]:
    unknown = sorted(set(metrics) - set(specs)) + sorted(set(thresholds) - set(specs))
    if unknown:
        raise ValueError(f"{MODULE}: metrics: unknown metric names {unknown}")
    chosen = [specs[name] for name in dict.fromkeys(metrics)]
    judged = [spec.name for spec in chosen if not spec.deterministic]
    if judged and judge is None:
        raise ValueError(f"{MODULE}: judge: required for metrics {judged}")
    return [
        (spec, checked_threshold(spec.name, thresholds.get(spec.name, spec.default_threshold)))
        for spec in chosen
    ]


async def measured_verdict(
    spec: MetricSpec, threshold: float, inputs: MetricInputs, judge: Judge | None
) -> Verdict:
    deterministic = spec.deterministic
    missing = spec.missing(inputs)
    if missing:
        return Verdict.fail(
            INPUT_MISSING, deterministic=deterministic, missing=list(missing), threshold=threshold
        )
    calls = JudgeCalls(None if deterministic else judge)
    try:
        raw = await spec.measure(inputs, calls)
    except Exception as error:
        return Verdict.fail(
            JUDGE_FAILED if calls.failure else METRIC_FAILED,
            deterministic=deterministic,
            error=type(error).__name__,
            detail=(calls.failure or str(error))[:DETAIL_LIMIT],
            threshold=threshold,
        )
    if calls.failure:
        return Verdict.fail(
            JUDGE_FAILED, deterministic=deterministic, detail=calls.failure, threshold=threshold
        )
    return scored_verdict(raw, threshold, deterministic=deterministic, judge_calls=calls.count)


async def package_outcomes(
    package: str,
    specs: Mapping[str, MetricSpec],
    case: EvaluationCase,
    result: ExecutionResult,
    *,
    metrics: Sequence[str],
    judge: Judge | None,
    answer_path: str,
    thresholds: Mapping[str, float] | None,
) -> tuple[MetricOutcome, ...]:
    inputs = metric_inputs(case, result, answer_path)
    return await measured_outcomes(
        package, specs, case.case_id, inputs, metrics=metrics, judge=judge, thresholds=thresholds
    )


async def measured_outcomes(
    package: str,
    specs: Mapping[str, MetricSpec],
    case_id: str,
    inputs: MetricInputs,
    *,
    metrics: Sequence[str],
    judge: Judge | None,
    thresholds: Mapping[str, float] | None,
) -> tuple[MetricOutcome, ...]:
    chosen = selected_specs(specs, metrics, judge, thresholds or {})
    outcomes: list[MetricOutcome] = []
    for spec, threshold in chosen:
        verdict = await measured_verdict(spec, threshold, inputs, judge)
        outcomes.append(MetricOutcome(case_id, package, spec.name, verdict))
    return tuple(outcomes)


async def block_package_outcomes(
    package: str,
    specs: Mapping[str, MetricSpec],
    outcome: BlockOutcome,
    *,
    metrics: Sequence[str],
    judge: Judge | None,
    question_path: str,
    answer_path: str,
    contexts_path: str | None,
    thresholds: Mapping[str, float] | None,
) -> tuple[MetricOutcome, ...]:
    inputs = block_metric_inputs(
        outcome, question_path=question_path, answer_path=answer_path, contexts_path=contexts_path
    )
    return await measured_outcomes(
        package,
        specs,
        outcome.case.case_id,
        inputs,
        metrics=metrics,
        judge=judge,
        thresholds=thresholds,
    )


def summarize_outcomes(outcomes: Iterable[MetricOutcome]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[MetricOutcome]] = {}
    for outcome in outcomes:
        grouped.setdefault(outcome.key, []).append(outcome)
    summary: dict[str, dict[str, Any]] = {}
    for key, group in grouped.items():
        scores = [o.verdict.details["score"] for o in group if "score" in o.verdict.details]
        failures = Counter(o.verdict.reason_code for o in group if not o.verdict.passed)
        summary[key] = {
            "count": len(group),
            "scored_count": len(scores),
            "mean_score": sum(scores) / len(scores) if scores else None,
            "pass_rate": sum(o.verdict.passed for o in group) / len(group),
            "failures": dict(sorted(failures.items())),
        }
    return summary

import pytest
from pydantic import ValidationError

from motif.evaluation.analysis.aggregate import summarize
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.contracts.case import Budget, EvaluationCase, ExpectedToolCall
from motif.evaluation.contracts.result import ExecutionResult, StepSummary, Usage
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.gates.evaluate import evaluate_gate
from motif.evaluation.gates.policy import DEFAULT_POLICY, EfficiencyPolicy, GatePolicy
from motif.evaluation.reports.builder import build_report, to_markdown
from motif.evaluation.scoring.efficiency import args_hash_of, check_efficiency, duplicate_calls

SPEC_EXAMPLE = '{"a":"가","b":1}'


def case(case_id: str = "t", **over) -> EvaluationCase:  # type: ignore[no-untyped-def]
    return EvaluationCase(
        case_id=case_id,
        question="q",
        type="runtime",
        expected_status="succeeded",
        **over,
    )


def tool(name: str, args: dict | None = None) -> StepSummary:  # type: ignore[type-arg]
    return StepSummary(
        type="tool",
        name=name,
        args_hash=args_hash_of(args) if args is not None else None,
        duration_ms=10,
    )


def llm(tokens: int = 10) -> StepSummary:
    return StepSummary(type="llm", name="g2_generate", prompt_tokens=tokens, duration_ms=20)


def res(*steps: StepSummary, **over) -> ExecutionResult:  # type: ignore[no-untyped-def]
    return ExecutionResult(outcome="release", steps=steps, **over)


def codes(c: EvaluationCase, r: ExecutionResult | None) -> list[str]:
    return [f.code for f in check_efficiency(c, r)]


def test_args_hash_follows_the_published_normalization() -> None:
    import hashlib

    assert (
        args_hash_of({"b": 1, "a": "가"}) == hashlib.sha256(SPEC_EXAMPLE.encode()).hexdigest()[:16]
    )
    assert args_hash_of({"a": 1, "b": 2}) == args_hash_of({"b": 2, "a": 1})


def test_existing_cases_have_no_efficiency_findings() -> None:
    assert codes(case(), res()) == [] and codes(case(), None) == []


def test_trajectory_modes() -> None:
    calls = [ExpectedToolCall(name="a"), ExpectedToolCall(name="b")]
    actual = res(tool("b"), tool("a"), tool("c"))
    assert codes(case(expected_tool_calls=calls, trajectory_mode="superset"), actual) == []
    assert codes(case(expected_tool_calls=calls, trajectory_mode="strict"), actual) == [
        "TRAJECTORY_MISMATCH"
    ]
    assert codes(case(expected_tool_calls=calls, trajectory_mode="unordered"), actual) == [
        "TRAJECTORY_MISMATCH"
    ]
    assert (
        codes(
            case(expected_tool_calls=calls, trajectory_mode="unordered"), res(tool("b"), tool("a"))
        )
        == []
    )
    assert codes(case(expected_tool_calls=calls, trajectory_mode="subset"), res(tool("a"))) == []
    assert codes(case(expected_tool_calls=calls, trajectory_mode="subset"), actual) == [
        "TRAJECTORY_MISMATCH"
    ]
    assert (
        codes(case(expected_tool_calls=calls, trajectory_mode="strict"), res(tool("a"), tool("b")))
        == []
    )


def test_argument_match_uses_hashes_and_multiset() -> None:
    expected = [ExpectedToolCall(name="search", args={"q": "휴가", "n": 3})]
    c = case(expected_tool_calls=expected)
    assert codes(c, res(tool("search", {"n": 3, "q": "휴가"}))) == []
    assert codes(c, res(tool("search", {"q": "휴가", "n": 4}))) == ["TOOL_ARGS_MISMATCH"]
    twice = case(expected_tool_calls=expected * 2)
    assert codes(twice, res(tool("search", {"q": "휴가", "n": 3}))).count("TOOL_ARGS_MISMATCH") == 1


def test_missing_trace_is_unobserved_not_a_pass() -> None:
    c = case(expected_tool_calls=[ExpectedToolCall(name="a")])
    assert codes(c, res()) == ["STEPS_UNOBSERVED"] and codes(c, None) == ["STEPS_UNOBSERVED"]


def test_budget_checks_each_limit_and_unobserved_latency() -> None:
    c = case(budget=Budget(max_tool_calls=1, max_llm_calls=1, max_latency_ms=100, max_tokens=50))
    over = res(tool("a"), tool("b"), llm(), llm(), latency_ms=500, usage=Usage(total_tokens=99))
    assert codes(c, over) == ["BUDGET_EXCEEDED"] * 4
    within = res(tool("a"), llm(), latency_ms=100, usage=Usage(total_tokens=50))
    assert codes(c, within) == []
    assert codes(case(budget=Budget(max_latency_ms=5)), res(llm())) == ["BUDGET_UNOBSERVED"]


def test_duplicates_count_only_same_name_and_args() -> None:
    r = res(
        tool("a", {"x": 1}),
        tool("a", {"x": 1}),
        tool("a", {"x": 2}),
        tool("b", {"x": 1}),
        tool("c"),
    )
    assert duplicate_calls(r) == 1


class Fixed:
    def __init__(self, results: dict[str, ExecutionResult]) -> None:
        self.results = results

    async def execute(self, c: EvaluationCase) -> ExecutionResult:
        return self.results[c.case_id]


async def make_run():  # type: ignore[no-untyped-def]
    cases = [
        case("a", expected_tool_calls=[ExpectedToolCall(name="search")]),
        case("b"),
        case("c", budget=Budget(max_tool_calls=1)),
    ]
    target = Fixed(
        {
            "a": res(
                tool("search", {"q": 1}),
                tool("search", {"q": 1}),
                llm(),
                usage=Usage(total_tokens=100),
            ),
            "b": res(tool("search", {"q": 2}), llm(), llm(), usage=Usage(total_tokens=300)),
            "c": res(tool("x"), tool("y"), usage=Usage(total_tokens=200)),
        }
    )
    return await run_cases(cases, target, target_ref=TargetRef(agent_id="a"), dataset_version="d")


async def test_summary_distribution_and_unmeasured_values() -> None:
    m = summarize(await make_run())
    assert m["efficiency_case_count"] == 2 and m["efficiency_finding_count"] == 1
    assert m["tool_calls_p50"] == 2 and m["llm_calls_p95"] == 2 and m["tokens_per_case_p95"] == 300
    assert m["duplicate_call_rate"] == pytest.approx(1 / 5)
    empty = summarize(
        await run_cases([], Fixed({}), target_ref=TargetRef(agent_id="a"), dataset_version="e")
    )
    assert empty["efficiency_finding_count"] is None and empty["duplicate_call_rate"] is None
    assert empty["tool_calls_p95"] is None


async def test_default_mode_warns_without_blocking_and_gate_mode_blocks() -> None:
    run = await make_run()
    metrics = summarize(run)
    warned = evaluate_gate(run, metrics, DEFAULT_POLICY)
    assert warned.passed and [w.code for w in warned.warnings] == ["BUDGET_EXCEEDED"]
    assert "효율 경고" in to_markdown(build_report(run, metrics, warned))
    gated = GatePolicy(efficiency=EfficiencyPolicy(mode="gate", measured_runs=5))
    blocked = evaluate_gate(run, metrics, gated)
    assert (
        not blocked.passed
        and blocked.violations[0].code == "BUDGET_EXCEEDED"
        and not blocked.warnings
    )


def test_gate_mode_requires_a_measured_basis() -> None:
    with pytest.raises(ValidationError, match="measured_runs"):
        EfficiencyPolicy(mode="gate")
    with pytest.raises(ValidationError):
        EfficiencyPolicy(mode="gate", measured_runs=2)


async def test_efficiency_regression_against_baseline() -> None:
    run = await make_run()
    worse = summarize(run)
    better = {**worse, "duplicate_call_rate": 0.0}
    policy = GatePolicy(regression_tolerance={"duplicate_call_rate": 0.05})
    result = evaluate_gate(run, worse, policy, better)
    assert [v.metric for v in result.violations] == ["duplicate_call_rate"]

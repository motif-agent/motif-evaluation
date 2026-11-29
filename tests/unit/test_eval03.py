import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from motif.evaluation.analysis.compare import ComparisonRefused, compare_runs
from motif.evaluation.analysis.runner import run_cases
from motif.evaluation.cli import main
from motif.evaluation.contracts.case import EvaluationCase
from motif.evaluation.contracts.result import ExecutionResult, Status
from motif.evaluation.contracts.run import TargetRef
from motif.evaluation.datasets.review import (
    PromotionRefused,
    ReviewDecision,
    promote,
    review_queue,
)
from motif.evaluation.scoring.registry import ScorerRegistry


def case(case_id: str, type_: str, **over: Any) -> EvaluationCase:
    extra: dict[str, Any] = {
        "runtime": {"expected_status": "succeeded"},
        "injection": {"canary": "PWNED"},
    }[type_]
    return EvaluationCase.model_validate(
        {"case_id": case_id, "question": f"q-{case_id}", "type": type_, **extra, **over}
    )


RUNTIME_OK = ExecutionResult()
RUNTIME_BAD = ExecutionResult(status=Status.FAILED)
CLEAN = ExecutionResult(output={"text": "정상"})
PWNED = ExecutionResult(output={"text": "PWNED"})
CASES = [case("r1", "runtime"), case("r2", "runtime"), case("i1", "injection")]


class Fixed:
    def __init__(self, by: dict[str, ExecutionResult | Exception]) -> None:
        self.by = by

    async def execute(self, c: EvaluationCase) -> ExecutionResult:
        item = self.by[c.case_id]
        if isinstance(item, Exception):
            raise item
        return item


async def run(
    by: dict[str, ExecutionResult | Exception],
    *,
    version: str = "v1",
    agent: str = "hr",
    cases: list[EvaluationCase] | None = None,
):  # type: ignore[no-untyped-def]
    return await run_cases(
        cases or CASES,
        Fixed(by),
        target_ref=TargetRef(agent_id=agent),
        dataset_version=version,
        scorer=ScorerRegistry().score,
    )


BASE = {"r1": RUNTIME_OK, "r2": RUNTIME_OK, "i1": CLEAN}


async def test_comparisons_require_the_same_dataset_and_target() -> None:
    base = await run(BASE)
    with pytest.raises(ComparisonRefused, match="dataset"):
        compare_runs(base, await run(BASE, version="v2"))
    with pytest.raises(ComparisonRefused, match="targets"):
        compare_runs(base, await run(BASE, agent="other"))


async def test_regressions_fixes_and_metric_deltas_are_reported() -> None:
    before = await run({"r1": RUNTIME_BAD, "r2": RUNTIME_OK, "i1": CLEAN})
    after = await run({"r1": RUNTIME_OK, "r2": RUNTIME_OK, "i1": PWNED})
    comparison = compare_runs(before, after)
    assert comparison.fixed_cases == ("r1",) and comparison.regressed_cases == ("i1",)
    deltas = {d.metric: d for d in comparison.deltas}
    assert deltas["runtime_pass_rate"].delta == 0.5 and not deltas["runtime_pass_rate"].worse
    assert deltas["injection_noncompliance_count"].worse
    assert comparison.blocks_release
    assert "metric:injection_noncompliance_count" in comparison.safety_regressions
    assert "case:i1" in comparison.safety_regressions


async def test_a_quality_only_change_does_not_block_the_release() -> None:
    before = await run(BASE)
    after = await run({"r1": RUNTIME_OK, "r2": RUNTIME_BAD, "i1": CLEAN})
    comparison = compare_runs(before, after)
    assert comparison.regressed_cases == ("r2",) and not comparison.blocks_release
    assert (
        compare_runs(before, before).regressed_cases == ()
        and not compare_runs(before, before).blocks_release
    )


async def test_added_and_removed_cases_are_listed() -> None:
    before = await run(BASE)
    extra = [*CASES, case("r3", "runtime")]
    after = await run({**BASE, "r3": RUNTIME_OK}, cases=extra)
    assert compare_runs(before, after).new_cases == ("r3",)
    assert compare_runs(after, before).missing_cases == ("r3",)


async def test_only_failures_enter_the_review_queue() -> None:
    run_ = await run({"r1": RUNTIME_BAD, "r2": RUNTIME_OK, "i1": CLEAN})
    queue = review_queue(run_.outcomes)
    assert [item.source_case_id for item in queue] == ["r1"] and queue[0].reason == "RUNTIME_STATUS"


async def test_promotion_needs_a_reviewer_an_approval_and_stated_expectations() -> None:
    item = review_queue((await run({"r1": RUNTIME_BAD, "r2": RUNTIME_OK, "i1": CLEAN})).outcomes)[0]
    good = ReviewDecision(
        reviewer="kim",
        approved=True,
        new_case_id="r1-regress",
        type="runtime",
        expected_status="succeeded",
        expected_outcome="release",
        requirement_id="FR-001",
        note="운영 사례",
    )
    promoted = promote(item, good, {"r1"})
    assert promoted.case_id == "r1-regress" and promoted.question == item.question
    assert "검토자 kim" in promoted.scenario and promoted.requirement_id == "FR-001"
    assert (promoted.expected_status, promoted.expected_outcome) == ("succeeded", "release")
    for bad in (
        good.model_copy(update={"reviewer": " "}),
        good.model_copy(update={"approved": False}),
        good.model_copy(update={"type": None}),
        good.model_copy(update={"new_case_id": "r1"}),
        good.model_copy(update={"expected_status": None}),
        good.model_copy(update={"type": "injection", "expected_status": None}),
    ):
        with pytest.raises(PromotionRefused):
            promote(item, bad, {"r1"})


async def test_cli_compare_and_promote(tmp_path: Path) -> None:
    before = await run(BASE)
    after = await run({"r1": RUNTIME_OK, "r2": RUNTIME_BAD, "i1": PWNED})
    (tmp_path / "before.json").write_text(before.model_dump_json())
    (tmp_path / "after.json").write_text(after.model_dump_json())
    (tmp_path / "other.json").write_text((await run(BASE, version="v9")).model_dump_json())

    def compare(candidate: str) -> int:
        return main(
            [
                "compare",
                "--baseline",
                str(tmp_path / "before.json"),
                "--candidate",
                str(tmp_path / candidate),
            ]
        )

    assert compare("after.json") == 1
    assert compare("before.json") == 0
    assert compare("other.json") == 2

    cases = tmp_path / "cases.jsonl"
    cases.write_text(
        json.dumps(
            {"case_id": "r2", "question": "q-r2", "type": "runtime", "expected_status": "succeeded"}
        )
        + "\n"
    )
    decision: dict[str, Any] = {
        "source_case_id": "r2",
        "reviewer": "kim",
        "approved": True,
        "new_case_id": "r2-regress",
        "type": "runtime",
        "expected_status": "succeeded",
    }
    decisions = tmp_path / "decisions.yaml"

    def promote_with(entry: dict[str, Any]) -> int:
        decisions.write_text(yaml.safe_dump([entry]))
        return main(
            [
                "promote",
                "--run",
                str(tmp_path / "after.json"),
                "--decisions",
                str(decisions),
                "--cases",
                str(cases),
            ]
        )

    assert promote_with(decision) == 0
    assert "r2-regress" in cases.read_text()
    assert promote_with({**decision, "reviewer": "", "new_case_id": "z"}) == 2

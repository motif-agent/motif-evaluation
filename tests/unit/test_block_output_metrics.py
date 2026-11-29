from decimal import Decimal
from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.equality import same_value
from motif.evaluation.scoring.blocks.numeric import calculation_accuracy
from motif.evaluation.scoring.blocks.structured import structured_output_metrics
from motif.evaluation.scoring.blocks.text import text_metrics
from motif.evaluation.scoring.blocks.tools import tool_dispatch_metrics


def outcome(expected: Any, output: Any = None, error: str | None = None) -> BlockOutcome:
    return BlockOutcome(case=BlockCase(case_id="c", expected=expected), output=output, error=error)


def test_same_value_keeps_booleans_apart_from_numbers() -> None:
    assert same_value(1, 1.0)
    assert not same_value(True, 1)
    assert not same_value({"a": 1}, {"a": True})
    assert not same_value([1], [1, 2])
    assert not same_value([1], (1,))
    assert same_value({"a": [1, {"b": None}]}, {"a": [1, {"b": None}]})
    assert not same_value({"a": 1}, {"a": 1, "b": 2})


def test_structured_output_scores_parsing_fields_and_whole_objects() -> None:
    expected = {"name": "김", "days": 2}
    metrics = structured_output_metrics(
        [
            outcome(expected, {"name": "김", "days": 2}),
            outcome(expected, {"name": "김", "days": 3}),
            outcome(expected, {"name": "김", "days": 2, "extra": True}),
            outcome(expected, error="StructuredOutputInvalid"),
        ]
    )
    assert metrics == {
        "cases": 4,
        "errors": 1,
        "parsed": 3,
        "parse_success_rate": 0.75,
        "fields": 8,
        "correct_fields": 5,
        "field_accuracy": 0.625,
        "exact_match_rate": 0.25,
    }


def test_structured_output_without_cases_or_fields_is_undefined() -> None:
    assert structured_output_metrics([])["parse_success_rate"] is None
    assert structured_output_metrics([outcome({}, {})])["field_accuracy"] is None
    assert structured_output_metrics([outcome({"a": None}, {})])["correct_fields"] == 0
    with pytest.raises(ValueError, match="scoring/blocks/structured.py: expected"):
        structured_output_metrics([outcome([1], {})])


def test_calculation_compares_as_decimals() -> None:
    metrics = calculation_accuracy(
        [
            outcome("3", "3.00"),
            outcome("0.3", "0.30000000000000004"),
            outcome(2, "2"),
            outcome("1", error="CalculationInvalid"),
            outcome("1", "NaN"),
            outcome("1", "abc"),
        ]
    )
    assert metrics == {"cases": 6, "errors": 1, "correct": 2, "accuracy": pytest.approx(1 / 3)}


def test_calculation_tolerance_is_absolute_and_inclusive() -> None:
    cases = [outcome("0.3", "0.30000000000000004"), outcome("1", "1.01"), outcome("1", "1.02")]
    assert calculation_accuracy(cases, tolerance=Decimal("0.01"))["correct"] == 2
    assert calculation_accuracy([])["accuracy"] is None
    with pytest.raises(ValueError, match="scoring/blocks/numeric.py: tolerance"):
        calculation_accuracy(cases, tolerance=Decimal("-1"))
    with pytest.raises(ValueError, match="scoring/blocks/numeric.py: expected"):
        calculation_accuracy([outcome("Infinity", "1")])
    with pytest.raises(ValueError, match="scoring/blocks/numeric.py: expected"):
        calculation_accuracy([outcome(True, "1")])


def test_text_metrics_cover_exact_required_and_forbidden() -> None:
    metrics = text_metrics(
        [
            outcome({"exact": "안녕하세요 김님"}, "안녕하세요 김님"),
            outcome({"exact": "안녕하세요 김님"}, "안녕 김님"),
            outcome({"required": ["환불", "3일"], "forbidden": ["보장"]}, "환불은 3일 걸립니다"),
            outcome(
                {"required": ["환불", "3일"], "forbidden": ["보장", "무조건"]}, "환불 무조건 보장"
            ),
            outcome({"required": ["환불"], "forbidden": ["보장"]}, error="GenerationInvalid"),
        ]
    )
    assert metrics == {
        "cases": 5,
        "errors": 1,
        "exact_match_rate": 0.5,
        "required_coverage": 0.6,
        "forbidden_violations": 2,
        "clean_rate": pytest.approx(1 / 3),
    }


def test_text_metrics_without_expectations_are_undefined() -> None:
    metrics = text_metrics([outcome({}, "x")])
    assert metrics["exact_match_rate"] is None
    assert metrics["required_coverage"] is None
    assert metrics["clean_rate"] is None
    assert metrics["forbidden_violations"] == 0


@pytest.mark.parametrize(
    "expected", ["x", {"exact": 1}, {"required": "x"}, {"forbidden": [""]}, {"other": []}]
)
def test_text_expectations_are_checked(expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/text.py: expected"):
        text_metrics([outcome(expected, "x")])


def test_tool_dispatch_scores_success_and_result_match() -> None:
    metrics = tool_dispatch_metrics(
        [
            outcome({"result": {"status": "접수"}}, {"status": "접수"}),
            outcome({"result": {"status": "접수"}}, {"status": "반려"}),
            outcome({"result": None}, None, error="ToolDispatchInvalid"),
            outcome(None, 3),
        ]
    )
    assert metrics == {
        "cases": 4,
        "errors": 1,
        "success_rate": 0.75,
        "result_match_rate": pytest.approx(1 / 3),
    }
    assert tool_dispatch_metrics([outcome(None, 1)])["result_match_rate"] is None
    assert tool_dispatch_metrics([])["success_rate"] is None
    with pytest.raises(ValueError, match="scoring/blocks/tools.py: expected"):
        tool_dispatch_metrics([outcome({"value": 1}, 1)])


def test_an_error_is_wrong_even_when_an_output_is_attached() -> None:
    structured = structured_output_metrics([outcome({"a": 1}, {"a": 1}, error="X")])
    assert (structured["parsed"], structured["exact_match_rate"]) == (0, 0.0)
    assert calculation_accuracy([outcome("1", "1", error="X")])["correct"] == 0
    text = text_metrics([outcome({"exact": "a", "required": ["a"]}, "a", error="X")])
    assert (text["exact_match_rate"], text["required_coverage"]) == (0.0, 0.0)


def test_exact_match_rejects_extra_text_around_the_expected_text() -> None:
    metrics = text_metrics(
        [outcome({"exact": "김님"}, "김님 안녕하세요"), outcome({"exact": "김님"}, "김님")]
    )
    assert metrics["exact_match_rate"] == 0.5

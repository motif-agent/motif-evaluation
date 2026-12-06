from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.equality import same_value
from motif.evaluation.scoring.blocks.structured import structured_output_metrics
from motif.evaluation.scoring.blocks.text import text_metrics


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


def test_an_error_is_wrong_even_when_an_output_is_attached() -> None:
    structured = structured_output_metrics([outcome({"a": 1}, {"a": 1}, error="X")])
    assert (structured["parsed"], structured["exact_match_rate"]) == (0, 0.0)
    text = text_metrics([outcome({"exact": "a", "required": ["a"]}, "a", error="X")])
    assert (text["exact_match_rate"], text["required_coverage"]) == (0.0, 0.0)


def test_exact_match_rejects_extra_text_around_the_expected_text() -> None:
    metrics = text_metrics(
        [outcome({"exact": "김님"}, "김님 안녕하세요"), outcome({"exact": "김님"}, "김님")]
    )
    assert metrics["exact_match_rate"] == 0.5

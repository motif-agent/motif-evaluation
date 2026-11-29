from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.labels import (
    classify_batch_metrics,
    classify_metrics,
    classify_multiple_metrics,
    link_entity_metrics,
    normalize_metrics,
    resolve_date_metrics,
)
from motif.evaluation.scoring.blocks.spans import extract_metrics, mask_pii_metrics


def outcome(
    expected: Any,
    output: Any = None,
    *,
    error: str | None = None,
    arguments: dict[str, Any] | None = None,
    case_id: str = "c",
) -> BlockOutcome:
    case = BlockCase(case_id=case_id, expected=expected, arguments=arguments or {})
    return BlockOutcome(case=case, output=output, error=error)


def chosen(*names: str, decided_by: str = "model") -> dict[str, Any]:
    return {
        "choices": [{"name": name, "confidence": None} for name in names],
        "decided_by": decided_by,
    }


def test_classify_counts_accuracy_per_label_scores_and_out_of_scope() -> None:
    outcomes = [
        outcome("refund", chosen("refund", decided_by="rules")),
        outcome("refund", chosen("delivery")),
        outcome("delivery", chosen("delivery")),
        outcome(None, chosen()),
        outcome(None, chosen("refund")),
        outcome("delivery", error="TimeoutError"),
    ]
    metrics = classify_metrics(outcomes)
    assert metrics["items"] == 6
    assert metrics["failed"] == 1
    assert metrics["accuracy"] == pytest.approx(3 / 6)
    assert metrics["in_scope_accuracy"] == pytest.approx(2 / 4)
    assert metrics["precision:refund"] == pytest.approx(1 / 2)
    assert metrics["recall:refund"] == pytest.approx(1 / 2)
    assert metrics["precision:delivery"] == pytest.approx(1 / 2)
    assert metrics["recall:delivery"] == pytest.approx(1 / 2)
    assert metrics["f1:delivery"] == pytest.approx(1 / 2)
    assert metrics["oos_precision"] == pytest.approx(1.0)
    assert metrics["oos_recall"] == pytest.approx(1 / 2)
    assert metrics["oos_f1"] == pytest.approx(2 / 3)
    assert metrics["in_scope_macro_f1"] == pytest.approx(1 / 2)
    assert metrics["macro_f1"] == pytest.approx((1 / 2 + 1 / 2 + 2 / 3) / 3)
    assert metrics["decided_by:rules"] == pytest.approx(1 / 6)
    assert metrics["decided_by:model"] == pytest.approx(4 / 6)
    assert metrics["decided_by:embedding"] == 0.0


def test_an_error_on_an_out_of_scope_case_is_wrong_not_a_correct_rejection() -> None:
    metrics = classify_metrics([outcome(None, error="ValueError")])
    assert metrics["accuracy"] == 0.0
    assert metrics["oos_recall"] == 0.0
    assert metrics["oos_precision"] is None
    assert metrics["in_scope_accuracy"] is None
    assert metrics["in_scope_macro_f1"] is None


def test_malformed_classify_output_counts_as_failed() -> None:
    metrics = classify_metrics([outcome("refund", {"choices": "refund"})])
    assert (metrics["failed"], metrics["accuracy"], metrics["recall:refund"]) == (1, 0.0, 0.0)


def test_classify_without_out_of_scope_keeps_macro_equal_to_in_scope_macro() -> None:
    metrics = classify_metrics(
        [outcome("refund", chosen("refund")), outcome("delivery", chosen("refund"))]
    )
    assert metrics["macro_f1"] == metrics["in_scope_macro_f1"]
    assert metrics["macro_f1"] == pytest.approx((2 / 3 + 0.0) / 2)
    assert metrics["oos_f1"] is None


def test_empty_classify_has_no_rates() -> None:
    metrics = classify_metrics([])
    assert metrics["items"] == 0
    assert metrics["accuracy"] is None
    assert metrics["macro_f1"] is None
    assert metrics["decided_by:model"] is None


def test_classify_rejects_a_non_label_expected_value() -> None:
    with pytest.raises(ValueError, match="scoring/blocks/labels.py: expected:"):
        classify_metrics([outcome(3, chosen("refund"))])


def test_multiple_labels_use_exact_set_match_and_micro_f1() -> None:
    outcomes = [
        outcome(["a", "b"], chosen("b", "a")),
        outcome(["a"], chosen("a", "c")),
        outcome([], chosen()),
        outcome(["b"], error="TimeoutError"),
    ]
    metrics = classify_multiple_metrics(outcomes)
    assert metrics["exact_match"] == pytest.approx(2 / 4)
    assert metrics["micro_precision"] == pytest.approx(3 / 4)
    assert metrics["micro_recall"] == pytest.approx(3 / 4)
    assert metrics["micro_f1"] == pytest.approx(3 / 4)
    assert metrics["oos_recall"] == 1.0
    assert metrics["failed"] == 1
    with pytest.raises(ValueError, match="list of strings"):
        classify_multiple_metrics([outcome("a", chosen("a"))])


def test_classify_batch_scores_each_element_and_fails_a_whole_broken_batch() -> None:
    outcomes = [
        outcome(["refund", None], [chosen("refund", decided_by="rules"), chosen()]),
        outcome(["delivery", "refund"], [chosen("delivery")]),
        outcome(["refund"], error="ClassificationInvalid"),
    ]
    metrics = classify_batch_metrics(outcomes)
    assert (metrics["batches"], metrics["failed_batches"], metrics["items"]) == (3, 1, 5)
    assert metrics["failed"] == 3
    assert metrics["accuracy"] == pytest.approx(2 / 5)
    assert metrics["recall:refund"] == pytest.approx(1 / 3)
    assert metrics["precision:refund"] == 1.0
    assert metrics["oos_f1"] == 1.0
    assert metrics["decided_by:rules"] == pytest.approx(1 / 5)
    with pytest.raises(ValueError, match="one label or null per text"):
        classify_batch_metrics([outcome("refund", [chosen("refund")])])


def linked(code: str | None, *candidates: str) -> dict[str, Any]:
    return {
        "code": code,
        "name": None,
        "candidates": [{"code": c, "name": c, "score": None} for c in candidates],
    }


def test_link_entity_reports_top1_no_link_and_candidate_recall() -> None:
    outcomes = [
        outcome("P1", linked("P1", "P1")),
        outcome("P2", linked(None, "P3", "P2")),
        outcome("P4", linked(None, "P5", "P6", "P4")),
        outcome(None, linked(None)),
        outcome(None, linked("P9", "P9")),
        outcome("P7", error="MasterResponseInvalid"),
    ]
    metrics = link_entity_metrics(outcomes, k=2)
    assert metrics["accuracy"] == pytest.approx(2 / 6)
    assert metrics["linked_accuracy"] == pytest.approx(1 / 4)
    assert metrics["no_link_accuracy"] == pytest.approx(1 / 2)
    assert metrics["candidate_recall@2"] == pytest.approx(2 / 4)
    assert link_entity_metrics([outcome(None, linked(None))])["candidate_recall@5"] is None
    assert link_entity_metrics([outcome(None, error="X")])["no_link_accuracy"] == 0.0
    with pytest.raises(ValueError, match="k: must be at least 1"):
        link_entity_metrics([], k=0)


def test_resolve_date_scores_exact_dates_unresolved_and_deciders() -> None:
    outcomes = [
        outcome("2026-11-27", {"value": "2026-11-27", "decided_by": "rules"}),
        outcome("2026-12-01", {"value": "2026-12-02", "decided_by": "model"}),
        outcome(None, {"value": None, "decided_by": "model"}),
        outcome(None, error="DateInvalid"),
    ]
    metrics = resolve_date_metrics(outcomes)
    assert metrics["accuracy"] == pytest.approx(2 / 4)
    assert metrics["resolved_accuracy"] == pytest.approx(1 / 2)
    assert metrics["unresolved_accuracy"] == pytest.approx(1 / 2)
    assert metrics["decided_by:rules"] == pytest.approx(1 / 4)
    assert metrics["decided_by:model"] == pytest.approx(2 / 4)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        resolve_date_metrics([outcome("20261127", {"value": "20261127", "decided_by": "rules"})])


def test_normalize_is_exact_match_and_errors_are_wrong() -> None:
    metrics = normalize_metrics(
        [outcome("a b", "a b"), outcome("a b", "a  b"), outcome("x", error="ValueError")]
    )
    assert (metrics["exact_match"], metrics["failed"]) == (pytest.approx(1 / 3), 1)
    assert normalize_metrics([])["exact_match"] is None
    with pytest.raises(ValueError, match="must be a string"):
        normalize_metrics([outcome(None, "x")])


def entity(kind: str, start: int, end: int) -> dict[str, Any]:
    return {"type": kind, "text": "x", "start": start, "end": end}


def test_extract_strict_and_lenient_spans_and_per_type_f1() -> None:
    outcomes = [
        outcome(
            [entity("date", 0, 4), entity("product", 10, 15)],
            {"entities": [entity("date", 0, 4), entity("product", 9, 15)]},
        ),
        outcome(
            [entity("product", 0, 3)],
            {"entities": [entity("date", 0, 3), entity("product", 5, 8)]},
        ),
        outcome([entity("date", 2, 6)], error="ExtractionInvalid"),
    ]
    metrics = extract_metrics(outcomes)
    assert metrics["precision"] == pytest.approx(1 / 4)
    assert metrics["recall"] == pytest.approx(1 / 4)
    assert metrics["f1"] == pytest.approx(1 / 4)
    assert metrics["lenient_precision"] == pytest.approx(2 / 4)
    assert metrics["lenient_recall"] == pytest.approx(2 / 4)
    assert metrics["f1:date"] == pytest.approx(2 * 1 / (2 * 1 + 1 + 1))
    assert metrics["f1:product"] == 0.0
    assert metrics["exact_case_rate"] == 0.0
    assert metrics["failed"] == 1


def test_lenient_matching_is_one_to_one_and_prefers_exact_pairs() -> None:
    metrics = extract_metrics(
        [
            outcome(
                [entity("date", 0, 10)],
                {"entities": [entity("date", 0, 4), entity("date", 5, 10)]},
            ),
            outcome(
                [entity("date", 0, 4), entity("date", 5, 8)],
                {"entities": [entity("date", 3, 6), entity("date", 0, 4)]},
            ),
        ]
    )
    assert metrics["lenient_precision"] == pytest.approx(3 / 4)
    assert metrics["lenient_recall"] == pytest.approx(3 / 3)


def test_touching_spans_do_not_overlap() -> None:
    metrics = extract_metrics(
        [outcome([entity("date", 0, 4)], {"entities": [entity("date", 4, 8)]})]
    )
    assert metrics["lenient_recall"] == 0.0


def test_empty_extract_cases_have_no_precision_or_recall() -> None:
    metrics = extract_metrics([outcome([], {"entities": []})])
    assert metrics["precision"] is None
    assert metrics["recall"] is None
    assert metrics["f1"] is None
    assert metrics["exact_case_rate"] == 1.0
    with pytest.raises(ValueError, match="scoring/blocks/spans.py: expected:"):
        extract_metrics([outcome([{"type": "date", "start": 3, "end": 1}], {"entities": []})])


def finding(kind: str, start: int, end: int) -> dict[str, Any]:
    return {"kind": kind, "start": start, "end": end}


def test_mask_pii_reports_findings_and_leaks_separately() -> None:
    text = "연락처 010-1234-5678 메일 a@b.co"
    phone = finding("mobile_phone", 4, 17)
    email = finding("email", 21, 27)
    outcomes = [
        outcome(
            [phone, email],
            {"text": "연락처 [mobile_phone] 메일 [email]", "findings": [phone, email]},
            arguments={"text": text},
        ),
        outcome(
            [phone, email],
            {"text": "연락처 [mobile_phone] 메일 a@b.co", "findings": [phone]},
            arguments={"text": text},
        ),
        outcome([], {"text": "안녕", "findings": []}, arguments={"text": "안녕"}),
        outcome([phone], error="ValueError", arguments={"text": text}),
    ]
    metrics = mask_pii_metrics(outcomes)
    assert metrics["precision"] == 1.0
    assert metrics["recall"] == pytest.approx(3 / 5)
    assert (metrics["pii_cases"], metrics["leaked_cases"]) == (3, 2)
    assert metrics["leak_rate"] == pytest.approx(2 / 3)
    assert metrics["exact_case_rate"] == pytest.approx(2 / 4)


def test_a_masked_text_that_still_holds_the_secret_leaks_even_with_findings() -> None:
    text = "번호 010-1234-5678"
    phone = finding("mobile_phone", 3, 16)
    metrics = mask_pii_metrics(
        [outcome([phone], {"text": text, "findings": [phone]}, arguments={"text": text})]
    )
    assert metrics["recall"] == 1.0
    assert metrics["leak_rate"] == 1.0


def test_mask_pii_without_pii_cases_has_no_leak_rate_and_needs_the_text() -> None:
    assert mask_pii_metrics([outcome([], {"text": "", "findings": []})])["leak_rate"] is None
    with pytest.raises(ValueError, match="needs a 'text' argument"):
        mask_pii_metrics([outcome([finding("email", 0, 3)], {"text": "", "findings": []})])


def test_single_label_classify_scores_the_first_choice() -> None:
    metrics = classify_metrics([outcome("refund", chosen("refund", "delivery"))])
    assert metrics["accuracy"] == 1.0


def test_an_error_outcome_is_wrong_even_when_it_carries_an_output() -> None:
    assert normalize_metrics([outcome("x", "x", error="Boom")])["exact_match"] == 0.0
    spans = extract_metrics(
        [outcome([entity("date", 0, 4)], {"entities": [entity("date", 0, 4)]}, error="Boom")]
    )
    assert (spans["failed"], spans["recall"], spans["exact_case_rate"]) == (1, 0.0, 0.0)

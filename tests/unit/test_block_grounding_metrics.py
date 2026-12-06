from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.answer import answer_metrics
from motif.evaluation.scoring.blocks.documents import edit_distance, parse_document_metrics
from motif.evaluation.scoring.package_metrics import block_metric_inputs


def outcome(
    expected: Any, output: Any = None, error: str | None = None, **arguments: Any
) -> BlockOutcome:
    case = BlockCase(case_id="c", arguments=arguments, expected=expected)
    return BlockOutcome(case=case, output=output, error=error)


def answered(text: str | None, *cited: str) -> dict[str, Any]:
    citations = [{"evidence_id": c, "quote": "인용문"} for c in cited]
    return {"text": text, "claims": [{"text": "주장", "citations": citations}] if cited else []}


def test_answer_counts_false_abstains_and_false_answers_separately() -> None:
    metrics = answer_metrics(
        [
            outcome({"abstain": False}, answered("답", "a")),
            outcome({"abstain": False}, answered(None)),
            outcome({"abstain": True}, answered(None)),
            outcome({"abstain": True}, answered("지어낸 답", "a")),
        ]
    )
    assert metrics["decision_accuracy"] == 0.5
    assert (metrics["false_abstain_rate"], metrics["false_answer_rate"]) == (0.5, 0.5)
    assert metrics["citation_precision"] is None


def test_an_error_is_neither_an_answer_nor_a_correct_abstention() -> None:
    metrics = answer_metrics(
        [
            outcome({"abstain": False, "evidence": ["a"]}, answered("답", "a"), error="X"),
            outcome({"abstain": True}, error="X"),
        ]
    )
    assert metrics["errors"] == 2
    assert metrics["decision_accuracy"] == 0.0
    assert (metrics["false_abstain_rate"], metrics["false_answer_rate"]) == (1.0, 0.0)
    assert metrics["citation_recall"] == 0.0


def test_citations_are_compared_as_sets_of_evidence_ids() -> None:
    metrics = answer_metrics(
        [outcome({"abstain": False, "evidence": ["a", "b"]}, answered("답", "a", "a", "c"))]
    )
    assert (metrics["citation_precision"], metrics["citation_recall"]) == (0.5, 0.5)


@pytest.mark.parametrize(
    "expected",
    [
        None,
        {},
        {"abstain": "no"},
        {"abstain": False, "evidence": "a"},
        {"abstain": False, "required": [""]},
        {"abstain": True, "evidence": ["a"]},
        {"abstain": False, "exact": "답"},
    ],
)
def test_a_malformed_answer_expectation_is_refused(expected: Any) -> None:
    with pytest.raises(ValueError):
        answer_metrics([outcome(expected, answered("답"))])


def pages(*texts: str) -> dict[str, Any]:
    return {"pages": [{"number": n, "text": t} for n, t in enumerate(texts, start=1)]}


def test_edit_distance_counts_insertions_deletions_and_substitutions() -> None:
    assert edit_distance("", "abc") == 3
    assert edit_distance("abc", "") == 3
    assert edit_distance("kitten", "sitting") == 3
    assert edit_distance("같다", "같다") == 0


def test_parse_compares_pages_after_collapsing_whitespace() -> None:
    metrics = parse_document_metrics([outcome({"pages": ["가 나\n다"]}, pages("가  나 다 "))])
    assert (metrics["character_error_rate"], metrics["exact_document_rate"]) == (0.0, 1.0)


def test_missing_and_extra_pages_are_character_errors() -> None:
    missing = parse_document_metrics([outcome({"pages": ["abcd", "ef"]}, pages("abcd"))])
    assert missing["character_error_rate"] == pytest.approx(2 / 6)
    assert (missing["page_count_accuracy"], missing["exact_page_rate"]) == (0.0, 0.5)
    extra = parse_document_metrics([outcome({"pages": ["ab"]}, pages("ab", "xyz"))])
    assert extra["character_error_rate"] == pytest.approx(3 / 2)
    assert extra["exact_document_rate"] == 0.0


def test_an_error_or_a_broken_output_misses_every_character() -> None:
    metrics = parse_document_metrics(
        [
            outcome({"pages": ["abc"]}, pages("abc"), error="X"),
            outcome({"pages": ["de"]}, {"pages": [{"number": 1, "text": 7}]}),
        ]
    )
    assert metrics["character_error_rate"] == 1.0
    assert (metrics["errors"], metrics["page_count_accuracy"]) == (1, 0.0)


@pytest.mark.parametrize(
    "expected", [None, {"pages": []}, {"pages": [1]}, {"pages": ["a"], "x": 1}]
)
def test_a_malformed_page_expectation_is_refused(expected: Any) -> None:
    with pytest.raises(ValueError):
        parse_document_metrics([outcome(expected, pages("a"))])


def test_block_inputs_read_the_question_contexts_and_answer_from_the_case_and_output() -> None:
    docs = [{"id": "a", "text": "근거 A"}, {"id": "b", "text": " "}, "근거 C"]
    inputs = block_metric_inputs(
        outcome(None, {"text": "답"}, question="질문", documents=docs),
        question_path="question",
        answer_path="text",
        contexts_path="documents",
    )
    assert (inputs.question, inputs.answer, inputs.contexts) == ("질문", "답", ("근거 A", "근거 C"))
    structured = block_metric_inputs(
        outcome(None, "생성문", input={"q": "질문", "docs": ["근거"]}),
        question_path="input",
        answer_path="",
        contexts_path="input.docs",
    )
    assert structured.question == '{"q": "질문", "docs": ["근거"]}'
    assert (structured.answer, structured.contexts) == ("생성문", ("근거",))
    failed = block_metric_inputs(
        outcome(None, "생성문", error="X", input="질문"),
        question_path="input",
        answer_path="",
        contexts_path=None,
    )
    assert failed.answer is None


def test_block_inputs_refuse_a_missing_question_or_malformed_contexts() -> None:
    with pytest.raises(ValueError):
        block_metric_inputs(
            outcome(None, "답"), question_path="input", answer_path="", contexts_path=None
        )
    with pytest.raises(ValueError):
        block_metric_inputs(
            outcome(None, "답", input="q", docs="근거"),
            question_path="input",
            answer_path="",
            contexts_path="docs",
        )

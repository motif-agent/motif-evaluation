from collections.abc import Sequence

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome
from motif.evaluation.scoring.blocks.counts import Metrics

MODULE = "scoring/blocks/documents.py"


def comparable(text: str) -> str:
    return " ".join(text.split())


def expected_pages(outcome: BlockOutcome) -> list[str]:
    expected = outcome.case.expected
    pages = expected.get("pages") if isinstance(expected, dict) else None
    if (
        set(expected or {}) != {"pages"}
        or not isinstance(pages, list)
        or not pages
        or not all(isinstance(page, str) for page in pages)
    ):
        raise ValueError(
            f"{MODULE}: expected: case '{outcome.case.case_id}' must be "
            '{"pages": [page text, ...]} with at least one page'
        )
    return [comparable(page) for page in pages]


def parsed_pages(outcome: BlockOutcome) -> list[str] | None:
    output = outcome.output
    if outcome.error is not None or not isinstance(output, dict):
        return None
    pages = output.get("pages")
    if not isinstance(pages, list):
        return None
    texts: list[str] = []
    for page in sorted((p for p in pages if isinstance(p, dict)), key=lambda p: p.get("number", 0)):
        text = page.get("text")
        if not isinstance(text, str):
            return None
        texts.append(comparable(text))
    return texts


def edit_distance(produced: str, expected: str) -> int:
    if len(produced) < len(expected):
        produced, expected = expected, produced
    previous = list(range(len(expected) + 1))
    for row, left in enumerate(produced, start=1):
        current = [row]
        for column, right in enumerate(expected, start=1):
            current.append(
                min(
                    previous[column] + 1,
                    current[column - 1] + 1,
                    previous[column - 1] + (left != right),
                )
            )
        previous = current
    return previous[-1]


def page_edits(produced: list[str], expected: list[str]) -> tuple[int, int]:
    edits = exact = 0
    for index, wanted in enumerate(expected):
        got = produced[index] if index < len(produced) else ""
        edits += edit_distance(got, wanted)
        exact += index < len(produced) and got == wanted
    edits += sum(len(extra) for extra in produced[len(expected) :])
    return edits, exact


def parse_document_metrics(outcomes: Sequence[BlockOutcome]) -> Metrics:
    characters = edits = pages = exact_pages = counted = exact_documents = 0
    for outcome in outcomes:
        expected = expected_pages(outcome)
        produced = parsed_pages(outcome)
        characters += sum(len(page) for page in expected)
        pages += len(expected)
        if produced is None:
            edits += sum(len(page) for page in expected)
            continue
        changed, exact = page_edits(produced, expected)
        edits += changed
        exact_pages += exact
        counted += len(produced) == len(expected)
        exact_documents += produced == expected
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "character_error_rate": ratio(edits, characters),
        "page_count_accuracy": ratio(counted, len(outcomes)),
        "exact_page_rate": ratio(exact_pages, pages),
        "exact_document_rate": ratio(exact_documents, len(outcomes)),
    }

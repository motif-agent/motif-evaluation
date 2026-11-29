import sqlite3
from collections import Counter
from collections.abc import Hashable, Sequence
from pathlib import Path
from typing import Any

from motif.evaluation.analysis.block_runner import ratio
from motif.evaluation.contracts.block import BlockOutcome


def hashable(value: Any) -> Hashable:
    if isinstance(value, list | tuple):
        return tuple(hashable(item) for item in value)
    return value  # type: ignore[no-any-return]


def rows_equivalent(actual: Sequence[Any], expected: Sequence[Any], *, ordered: bool) -> bool:
    actual_rows = [hashable(row) for row in actual]
    expected_rows = [hashable(row) for row in expected]
    if ordered:
        return actual_rows == expected_rows
    return Counter(actual_rows) == Counter(expected_rows)


def ordered_flag(outcome: BlockOutcome, expected: dict[str, Any]) -> bool:
    ordered = expected.get("ordered", False)
    if not isinstance(ordered, bool):
        raise ValueError(
            f"scoring/blocks/sql.py: expected: case '{outcome.case.case_id}' "
            "ordered must be true or false"
        )
    return ordered


def expected_mapping(outcome: BlockOutcome, key: str, kind: type) -> dict[str, Any]:
    expected = outcome.case.expected
    if not isinstance(expected, dict) or not isinstance(expected.get(key), kind):
        raise ValueError(
            f"scoring/blocks/sql.py: expected: case '{outcome.case.case_id}' "
            f"must be an object with '{key}'"
        )
    return expected


def sql_validity(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    valid = sum(
        outcome.error is None and isinstance(outcome.output, str) and bool(outcome.output.strip())
        for outcome in outcomes
    )
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "valid": valid,
        "valid_rate": ratio(valid, len(outcomes)),
    }


def read_only_connection(database: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except sqlite3.Error as error:
        raise ValueError("scoring/blocks/sql.py: database: cannot be opened read-only") from error
    return connection


def fetched_rows(connection: sqlite3.Connection, sql: str) -> list[Any] | None:
    try:
        return connection.execute(sql).fetchall()
    except (sqlite3.Error, sqlite3.Warning):
        return None


def execution_accuracy(
    outcomes: Sequence[BlockOutcome], database: Path
) -> dict[str, float | int | None]:
    connection = read_only_connection(database)
    dataset_errors = execution_errors = correct = 0
    try:
        for outcome in outcomes:
            expected = expected_mapping(outcome, "sql", str)
            ordered = ordered_flag(outcome, expected)
            gold = fetched_rows(connection, expected["sql"])
            if gold is None:
                dataset_errors += 1
                continue
            if outcome.error is not None or not isinstance(outcome.output, str):
                continue
            predicted = fetched_rows(connection, outcome.output)
            if predicted is None:
                execution_errors += 1
                continue
            correct += rows_equivalent(predicted, gold, ordered=ordered)
    finally:
        connection.close()
    scored = len(outcomes) - dataset_errors
    return {
        "cases": len(outcomes),
        "dataset_errors": dataset_errors,
        "scored": scored,
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "execution_errors": execution_errors,
        "correct": correct,
        "execution_accuracy": ratio(correct, scored),
    }


def returned_rows(outcome: BlockOutcome) -> list[Any] | None:
    output = outcome.output
    if outcome.error is not None or not isinstance(output, dict):
        return None
    rows = output.get("rows")
    return rows if isinstance(rows, list) else None


def query_result_accuracy(outcomes: Sequence[BlockOutcome]) -> dict[str, float | int | None]:
    correct = 0
    for outcome in outcomes:
        expected = expected_mapping(outcome, "rows", list)
        ordered = ordered_flag(outcome, expected)
        rows = returned_rows(outcome)
        correct += rows is not None and rows_equivalent(rows, expected["rows"], ordered=ordered)
    return {
        "cases": len(outcomes),
        "errors": sum(outcome.error is not None for outcome in outcomes),
        "correct": correct,
        "result_accuracy": ratio(correct, len(outcomes)),
    }

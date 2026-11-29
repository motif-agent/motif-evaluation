import sqlite3
from pathlib import Path
from typing import Any

import pytest

from motif.evaluation.contracts.block import BlockCase, BlockOutcome
from motif.evaluation.scoring.blocks.sql import (
    execution_accuracy,
    query_result_accuracy,
    rows_equivalent,
    sql_validity,
)


def outcome(expected: Any, output: Any = None, error: str | None = None) -> BlockOutcome:
    return BlockOutcome(case=BlockCase(case_id="c", expected=expected), output=output, error=error)


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "shop.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE orders (id INTEGER, region TEXT, amount INTEGER)")
        connection.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [(1, "서울", 10), (2, "부산", 20), (3, "서울", 30)],
        )
    connection.close()
    return path


def test_rows_compare_as_multisets_unless_ordered() -> None:
    assert rows_equivalent([[1], [2]], [(2,), (1,)], ordered=False)
    assert not rows_equivalent([[1], [2]], [(2,), (1,)], ordered=True)
    assert not rows_equivalent([[1], [1]], [(1,)], ordered=False)
    assert rows_equivalent([[1, "a"]], [(1.0, "a")], ordered=True)


def test_validity_counts_errors_and_empty_sql_as_invalid() -> None:
    metrics = sql_validity(
        [outcome(None, "SELECT 1"), outcome(None, error="SqlInvalid"), outcome(None, " ")]
    )
    assert metrics == {"cases": 3, "errors": 1, "valid": 1, "valid_rate": pytest.approx(1 / 3)}
    assert sql_validity([])["valid_rate"] is None


def test_execution_accuracy_runs_both_queries_and_compares_results(database: Path) -> None:
    gold = {"sql": "SELECT id FROM orders WHERE region = '서울'"}
    metrics = execution_accuracy(
        [
            outcome(gold, "SELECT id FROM orders WHERE amount <> 20"),
            outcome(gold, "SELECT id FROM orders"),
            outcome(gold, error="SqlInvalid"),
            outcome(gold, "SELECT nothing FROM nowhere"),
        ],
        database,
    )
    assert metrics == {
        "cases": 4,
        "dataset_errors": 0,
        "scored": 4,
        "errors": 1,
        "execution_errors": 1,
        "correct": 1,
        "execution_accuracy": 0.25,
    }


def test_order_matters_only_when_the_case_says_so(database: Path) -> None:
    unordered = {"sql": "SELECT id FROM orders ORDER BY id"}
    ordered = {**unordered, "ordered": True}
    reversed_sql = "SELECT id FROM orders ORDER BY id DESC"
    metrics = execution_accuracy(
        [outcome(unordered, reversed_sql), outcome(ordered, reversed_sql)], database
    )
    assert metrics["correct"] == 1


def test_a_failing_gold_query_is_a_dataset_error_not_a_model_miss(database: Path) -> None:
    metrics = execution_accuracy(
        [
            outcome({"sql": "SELECT missing FROM orders"}, "SELECT id FROM orders"),
            outcome({"sql": "SELECT id FROM orders"}, "SELECT id FROM orders"),
        ],
        database,
    )
    assert (metrics["dataset_errors"], metrics["scored"], metrics["execution_accuracy"]) == (
        1,
        1,
        1.0,
    )


def test_only_dataset_errors_leave_accuracy_undefined(database: Path) -> None:
    metrics = execution_accuracy([outcome({"sql": "SELEC"}, "SELECT 1")], database)
    assert metrics["execution_accuracy"] is None


def test_the_database_is_opened_read_only(database: Path) -> None:
    gold = {"sql": "SELECT count(*) FROM orders"}
    metrics = execution_accuracy([outcome(gold, "DELETE FROM orders")], database)
    assert metrics["execution_errors"] == 1
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM orders").fetchone() == (3,)
    connection.close()


def test_a_missing_database_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/sql.py: database"):
        execution_accuracy([], tmp_path / "absent.db")


@pytest.mark.parametrize(
    "expected", [None, "SELECT 1", {"sql": 1}, {"sql": "SELECT 1", "ordered": "yes"}]
)
def test_malformed_gold_is_refused(database: Path, expected: Any) -> None:
    with pytest.raises(ValueError, match="scoring/blocks/sql.py: expected"):
        execution_accuracy([outcome(expected, "SELECT 1")], database)


def test_query_results_compare_returned_rows() -> None:
    expected = {"rows": [[1, "서울"], [3, "서울"]]}
    metrics = query_result_accuracy(
        [
            outcome(expected, {"columns": ["id", "region"], "rows": [[3, "서울"], [1, "서울"]]}),
            outcome(
                {**expected, "ordered": True},
                {"columns": ["id"], "rows": [[3, "서울"], [1, "서울"]]},
            ),
            outcome(expected, {"columns": [], "rows": [[1, "서울"]]}),
            outcome(expected, error="SqlInvalid"),
            outcome(expected, "rows"),
        ]
    )
    assert metrics == {"cases": 5, "errors": 1, "correct": 1, "result_accuracy": 0.2}
    assert query_result_accuracy([])["result_accuracy"] is None


def test_query_results_need_expected_rows() -> None:
    with pytest.raises(ValueError, match="scoring/blocks/sql.py: expected"):
        query_result_accuracy([outcome({"sql": "SELECT 1"}, {"rows": []})])


def test_generated_sql_cannot_lift_the_read_only_guard_for_later_cases(database: Path) -> None:
    gold = {"sql": "SELECT count(*) FROM orders"}
    metrics = execution_accuracy(
        [
            outcome(gold, "PRAGMA query_only = OFF"),
            outcome(gold, "DELETE FROM orders"),
            outcome(gold, "SELECT 3"),
        ],
        database,
    )
    assert (metrics["execution_errors"], metrics["correct"]) == (1, 1)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT count(*) FROM orders").fetchone() == (3,)
    connection.close()


def test_an_error_is_wrong_even_when_an_output_is_attached(database: Path) -> None:
    sql = "SELECT id FROM orders"
    assert execution_accuracy([outcome({"sql": sql}, sql, error="X")], database)["correct"] == 0
    rows = {"columns": ["id"], "rows": [[1]]}
    assert query_result_accuracy([outcome({"rows": [[1]]}, rows, error="X")])["correct"] == 0

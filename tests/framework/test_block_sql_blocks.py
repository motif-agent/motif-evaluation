import sqlite3
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("motif.agent")
pytest.importorskip("sqlglot")

from block_support import scripted_model, target_for
from motif.agent.blocks.query_sql import query_sql
from motif.agent.blocks.repository.sql import SqlProvider, SqlQuery
from motif.agent.blocks.text_to_sql import SqlPolicy, text_to_sql

from motif.evaluation.analysis.block_runner import run_block_cases
from motif.evaluation.contracts.block import BlockCase
from motif.evaluation.scoring.blocks.sql import (
    execution_accuracy,
    query_result_accuracy,
    sql_validity,
)

POLICY = SqlPolicy(tables=frozenset({"orders"}), dialect="sqlite")


@pytest.fixture
def shop(tmp_path: Path) -> Path:
    path = tmp_path / "shop.db"
    connection = sqlite3.connect(path)
    with connection:
        connection.execute("CREATE TABLE orders (id INTEGER, region TEXT, amount INTEGER)")
        connection.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)",
            [(1, "서울", 10), (2, "부산", 20), (3, "서울", 30)],
        )
    connection.close()
    return path


async def test_text_to_sql_execution_accuracy_on_a_sqlite_file(shop: Path) -> None:
    model = scripted_model(
        {
            "서울 주문": {"sql": "SELECT id FROM orders WHERE region = '서울'"},
            "부산 주문": {"sql": "SELECT id FROM orders WHERE amount > 10"},
            "주문 삭제": {"sql": "DELETE FROM orders"},
            "합계": {"sql": "SELECT sum(amount) FROM orders"},
        }
    )
    target = target_for(
        text_to_sql, [model], {"model": model, "prompt": "SQL 로 바꿔라", "policy": POLICY}
    )
    cases = [
        BlockCase(
            case_id="seoul",
            arguments={"question": "서울 주문"},
            expected={"sql": "SELECT id FROM orders WHERE region = '서울'"},
        ),
        BlockCase(
            case_id="busan",
            arguments={"question": "부산 주문"},
            expected={"sql": "SELECT id FROM orders WHERE region = '부산'"},
        ),
        BlockCase(
            case_id="delete",
            arguments={"question": "주문 삭제"},
            expected={"sql": "SELECT count(*) FROM orders"},
        ),
        BlockCase(
            case_id="broken-gold",
            arguments={"question": "합계"},
            expected={"sql": "SELECT total FROM orders"},
        ),
    ]
    outcomes = await run_block_cases(cases, target.execute)
    assert outcomes[2].error == "SqlInvalid"
    assert sql_validity(outcomes)["valid_rate"] == 0.75
    metrics = execution_accuracy(outcomes, shop)
    assert metrics["dataset_errors"] == 1
    assert metrics["scored"] == 3
    assert metrics["execution_accuracy"] == pytest.approx(1 / 3)


async def test_query_sql_rows_are_compared_to_expected_rows(shop: Path) -> None:
    async def run(query: SqlQuery) -> Mapping[str, Any]:
        connection = sqlite3.connect(f"{shop.as_uri()}?mode=ro", uri=True)
        try:
            cursor = connection.execute(query.sql)
            columns = [column[0] for column in cursor.description]
            return {"columns": columns, "rows": [list(row) for row in cursor.fetchall()]}
        finally:
            connection.close()

    source = SqlProvider("shop", run)
    target = target_for(query_sql, [source], {"source": source, "policy": POLICY})
    expected = {"rows": [[1], [3]]}
    cases = [
        BlockCase(
            case_id="right",
            arguments={"sql": "SELECT id FROM orders WHERE region = '서울'"},
            expected=expected,
        ),
        BlockCase(case_id="wrong", arguments={"sql": "SELECT id FROM orders"}, expected=expected),
        BlockCase(case_id="denied", arguments={"sql": "SELECT * FROM users"}, expected=expected),
    ]
    metrics = query_result_accuracy(await run_block_cases(cases, target.execute))
    assert metrics == {
        "cases": 3,
        "errors": 1,
        "correct": 1,
        "result_accuracy": pytest.approx(1 / 3),
    }

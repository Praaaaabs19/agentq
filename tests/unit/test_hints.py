"""Phase 7 unit tests: fuzzy hint suggestions and syntax error hints."""

import sqlglot
from sqlglot.errors import ParseError

from agentq.cache.schema_facts import ColumnFact, SchemaFactsStore, TableFact
from agentq.feedback.hints import (
    suggest_for_db_error,
    suggest_for_syntax_error,
    try_auto_fix_identifier,
)


def _mock_facts() -> SchemaFactsStore:
    store = SchemaFactsStore()
    store._tables = {
        "lineitem": TableFact(
            name="lineitem",
            row_count=600_000,
            columns=[
                ColumnFact("l_orderkey", "INTEGER", False, True),
                ColumnFact("l_receiptdate", "TEXT", False, False),
                ColumnFact("l_commitdate", "TEXT", False, False),
                ColumnFact("l_shipmode", "TEXT", False, False),
            ],
        )
    }
    return store


def test_fuzzy_column_suggestion() -> None:
    facts = _mock_facts()
    hints = suggest_for_db_error(
        "no such column: l_recieptdate",
        "SELECT l_recieptdate FROM lineitem",
        facts,
    )
    assert any(h.kind == "did_you_mean" and h.suggestion == "l_receiptdate" for h in hints)
    assert any(h.kind == "schema_summary" for h in hints)


def test_fuzzy_table_suggestion() -> None:
    facts = _mock_facts()
    hints = suggest_for_db_error(
        "no such table: lineitm",
        "SELECT * FROM lineitm",
        facts,
    )
    assert any(h.kind == "did_you_mean" and h.suggestion == "lineitem" for h in hints)


def test_auto_fix_identifier() -> None:
    facts = _mock_facts()
    fixed = try_auto_fix_identifier(
        "no such column: l_recieptdate",
        "SELECT COUNT(*) FROM lineitem WHERE l_recieptdate > '1995-01-01'",
        facts,
    )
    assert fixed is not None
    fixed_sql, note = fixed
    assert "l_receiptdate" in fixed_sql
    assert "l_recieptdate" in note


def test_syntax_error_hint() -> None:
    try:
        sqlglot.parse_one("SELECT FROM WHERE", read="sqlite")
    except ParseError as exc:
        hints = suggest_for_syntax_error(exc)
        assert hints[0].kind == "syntax_error"

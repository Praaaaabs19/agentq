"""Phase 6 unit tests: sandbox statement validation."""

import pytest

from agentq.sandbox.manager import (
    SandboxValidationError,
    validate_sandbox_query,
    validate_whatif_statements,
)


def test_validate_whatif_allows_dml() -> None:
    stmts = validate_whatif_statements(
        [
            (
                "UPDATE lineitem SET l_receiptdate = date(l_receiptdate, '+2 days') "
                "WHERE l_shipmode = 'AIR'"
            ),
            "DELETE FROM nation WHERE n_nationkey = 0",
        ]
    )
    assert len(stmts) == 2


@pytest.mark.parametrize(
    "bad_stmt",
    [
        "DROP TABLE lineitem",
        "ALTER TABLE nation ADD COLUMN foo TEXT",
        "ATTACH DATABASE '/tmp/evil.db' AS evil",
        "PRAGMA journal_mode = OFF",
        "CREATE TABLE hack (x INT)",
        "DELETE FROM nation; DROP TABLE nation",
    ],
)
def test_validate_whatif_blocks_ddl_and_unsafe(bad_stmt: str) -> None:
    with pytest.raises(SandboxValidationError):
        validate_whatif_statements([bad_stmt])


def test_validate_sandbox_query_blocks_non_select() -> None:
    with pytest.raises(SandboxValidationError):
        validate_sandbox_query("DELETE FROM nation")
    assert validate_sandbox_query("SELECT COUNT(*) FROM nation").upper().startswith("SELECT")

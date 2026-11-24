"""Sandbox manager for isolated what-if queries using always-rolled-back transactions."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import sqlglot
from sqlglot import exp

from agentq.engine.adapter import QueryResult, QueryTimeoutError
from agentq.planner.cost import CostEstimator

_ALLOWED_WHATIF_TYPES = (exp.Insert, exp.Update, exp.Delete)


class SandboxValidationError(ValueError):
    """Raised when a what-if statement or query violates sandbox safety rules."""


def validate_whatif_statements(statements: list[str]) -> list[str]:
    """Validate what-if statements with sqlglot; only DML (INSERT/UPDATE/DELETE) is allowed."""
    validated: list[str] = []
    for raw in statements:
        raw_stripped = raw.strip()
        if not raw_stripped:
            continue
        upper = raw_stripped.upper()
        if any(
            kw in upper.split()
            for kw in ("ATTACH", "DETACH", "PRAGMA", "VACUUM", "REINDEX")
        ):
            raise SandboxValidationError(
                f"Disallowed command in what-if statement: {raw_stripped[:80]}"
            )
        trees = sqlglot.parse(raw_stripped, read="sqlite")
        if len(trees) != 1 or trees[0] is None:
            raise SandboxValidationError(
                "Each what-if entry must be a single SQL statement."
            )
        tree = trees[0]
        if not isinstance(tree, _ALLOWED_WHATIF_TYPES):
            raise SandboxValidationError(
                f"Only INSERT, UPDATE, DELETE allowed in what-if; got {type(tree).__name__}"
            )
        validated.append(tree.sql(dialect="sqlite"))
    return validated


def validate_sandbox_query(sql: str) -> str:
    """Validate that the sandbox probe query is a single SELECT/WITH query."""
    trees = sqlglot.parse(sql, read="sqlite")
    if len(trees) != 1 or trees[0] is None:
        raise SandboxValidationError("Sandbox query must be a single SELECT statement.")
    tree = trees[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise SandboxValidationError(
            f"Sandbox query must be SELECT; got {type(tree).__name__}"
        )
    return tree.sql(dialect="sqlite")


class SandboxManager:
    """Executes what-if statements and query inside a transaction that is always rolled back."""

    def __init__(self, db_path: Path, cost_estimator: CostEstimator) -> None:
        self.db_path = Path(db_path)
        self.cost_estimator = cost_estimator

    def run_what_if(
        self,
        *,
        sql: str,
        statements: list[str],
        max_rows: int = 1000,
        timeout_s: float = 30.0,
    ) -> tuple[QueryResult, int]:
        """Apply what-if statements in a rolled-back transaction and run `sql`."""
        clean_stmts = validate_whatif_statements(statements)
        clean_query = validate_sandbox_query(sql)
        est = self.cost_estimator.estimate(clean_query)

        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        start = time.perf_counter()
        timed_out = False

        if timeout_s > 0:
            deadline = start + timeout_s

            def _progress() -> int:
                nonlocal timed_out
                if time.perf_counter() > deadline:
                    timed_out = True
                    return 1
                return 0

            conn.set_progress_handler(_progress, 10_000)

        try:
            conn.execute("BEGIN")
            for stmt in clean_stmts:
                conn.execute(stmt)

            cur = conn.execute(clean_query)
            columns = [d[0] for d in (cur.description or [])]
            fetched = cur.fetchmany(max_rows + 1)
            truncated = len(fetched) > max_rows
            if truncated:
                fetched = fetched[:max_rows]
            rows = [list(r) for r in fetched]
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            qr = QueryResult(
                columns=columns,
                rows=rows,
                row_count=len(rows),
                truncated=truncated,
                elapsed_ms=round(elapsed_ms, 3),
                estimated_rows_scanned=est.estimated_rows_scanned,
                actual_rows_scanned=max(est.estimated_rows_scanned, len(rows)),
            )
            return qr, 1 + len(clean_stmts)
        except sqlite3.OperationalError as exc:
            if timed_out or "interrupted" in str(exc).lower():
                raise QueryTimeoutError(f"Sandbox query exceeded timeout of {timeout_s}s") from exc
            raise
        finally:
            conn.set_progress_handler(None, 0)
            try:
                conn.rollback()
            finally:
                conn.close()

"""Database adapter interface and SQLite implementation."""

from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class QueryResult:
    """Result of executing a SQL query against a database adapter."""

    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float
    estimated_rows_scanned: int = 0
    actual_rows_scanned: int = 0


class QueryTimeoutError(TimeoutError):
    """Raised when a query exceeds its execution timeout."""


class DBAdapter(ABC):
    """Abstract database adapter supporting SQLite and optional PostgreSQL."""

    @abstractmethod
    def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        max_rows: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        """Execute a read-only SQL query and return rows."""

    @abstractmethod
    def explain(self, sql: str) -> list[str]:
        """Return query plan lines for cost estimation."""

    @abstractmethod
    def list_tables(self, include_internal: bool = False) -> list[str]:
        """Return user table names (excluding agentq_ internal tables by default)."""

    @abstractmethod
    def table_info(self, table: str) -> list[dict[str, Any]]:
        """Return column metadata for a table."""

    @abstractmethod
    def foreign_keys(self, table: str) -> list[dict[str, Any]]:
        """Return foreign key metadata for a table."""

    @abstractmethod
    def row_count(self, table: str) -> int:
        """Return exact row count for a table."""

    @abstractmethod
    def close(self) -> None:
        """Close underlying database resources."""


class SQLiteAdapter(DBAdapter):
    """SQLite database adapter using stdlib sqlite3."""

    def __init__(self, db_path: str | Path, read_only: bool = True) -> None:
        self.db_path = Path(db_path)
        self.read_only = read_only
        if not self.db_path.exists():
            raise FileNotFoundError(f"SQLite database not found: {self.db_path}")

    def _connect(self, read_only: bool | None = None) -> sqlite3.Connection:
        ro = self.read_only if read_only is None else read_only
        if ro:
            uri = f"file:{self.db_path.resolve()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA cache_size = -524288")
            conn.execute("PRAGMA temp_store = MEMORY")
        else:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        max_rows: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        conn = self._connect()
        start = time.perf_counter()
        timed_out = False

        if timeout_s is not None and timeout_s > 0:
            deadline = start + timeout_s

            def _progress() -> int:
                nonlocal timed_out
                if time.perf_counter() > deadline:
                    timed_out = True
                    return 1
                return 0

            conn.set_progress_handler(_progress, 10_000)

        try:
            cur = conn.execute(sql, params)
            columns = [desc[0] for desc in (cur.description or [])]
            if max_rows is not None and max_rows >= 0:
                fetched = cur.fetchmany(max_rows + 1)
                truncated = len(fetched) > max_rows
                if truncated:
                    fetched = fetched[:max_rows]
            else:
                fetched = cur.fetchall()
                truncated = False
            rows = [list(r) for r in fetched]
            elapsed_ms = (time.perf_counter() - start) * 1000.0
            return QueryResult(
                columns=columns,
                rows=rows,
                row_count=len(rows),
                truncated=truncated,
                elapsed_ms=round(elapsed_ms, 3),
            )
        except sqlite3.OperationalError as exc:
            if timed_out or "interrupted" in str(exc).lower():
                raise QueryTimeoutError(f"Query exceeded timeout of {timeout_s}s") from exc
            raise
        finally:
            conn.set_progress_handler(None, 0)
            conn.close()

    def explain(self, sql: str) -> list[str]:
        conn = self._connect()
        try:
            cur = conn.execute(f"EXPLAIN QUERY PLAN {sql}")
            return [str(r["detail"]) for r in cur.fetchall()]
        finally:
            conn.close()

    def list_tables(self, include_internal: bool = False) -> list[str]:
        conn = self._connect()
        try:
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            names = [str(r["name"]) for r in cur.fetchall()]
            if not include_internal:
                names = [n for n in names if not n.startswith("agentq_")]
            return names
        finally:
            conn.close()

    def table_info(self, table: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            safe_table = table.replace('"', '""')
            cur = conn.execute(f'PRAGMA table_info("{safe_table}")')
            return [
                {
                    "cid": r["cid"],
                    "name": r["name"],
                    "type": r["type"],
                    "notnull": bool(r["notnull"]),
                    "default": r["dflt_value"],
                    "pk": bool(r["pk"]),
                }
                for r in cur.fetchall()
            ]
        finally:
            conn.close()

    def foreign_keys(self, table: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            safe_table = table.replace('"', '""')
            cur = conn.execute(f'PRAGMA foreign_key_list("{safe_table}")')
            return [
                {
                    "id": r["id"],
                    "table": r["table"],
                    "from": r["from"],
                    "to": r["to"],
                }
                for r in cur.fetchall()
            ]
        finally:
            conn.close()

    def row_count(self, table: str) -> int:
        conn = self._connect()
        try:
            safe_table = table.replace('"', '""')
            cur = conn.execute(f'SELECT COUNT(*) AS cnt FROM "{safe_table}"')
            row = cur.fetchone()
            return int(row["cnt"]) if row else 0
        finally:
            conn.close()

    def close(self) -> None:
        return None


class PostgresAdapter(DBAdapter):
    """Optional PostgreSQL database adapter using psycopg (requires `postgres` extra)."""

    def __init__(self, dsn: str) -> None:
        try:
            import psycopg  # type: ignore[import-not-found]
        except ImportError as exc:
            raise ImportError(
                "PostgresAdapter requires the `postgres` extra: `uv sync --extra postgres`"
            ) from exc
        self._psycopg = psycopg
        self.dsn = dsn

    def execute(
        self,
        sql: str,
        params: tuple[Any, ...] = (),
        max_rows: int | None = None,
        timeout_s: float | None = None,
    ) -> QueryResult:
        start = time.perf_counter()
        with self._psycopg.connect(self.dsn) as conn:
            with conn.cursor() as cur:
                if timeout_s is not None and timeout_s > 0:
                    cur.execute(f"SET LOCAL statement_timeout = {int(timeout_s * 1000)}")
                cur.execute(sql, params)
                columns = [d.name for d in (cur.description or [])]
                if max_rows is not None and max_rows >= 0:
                    fetched = cur.fetchmany(max_rows + 1)
                    truncated = len(fetched) > max_rows
                    if truncated:
                        fetched = fetched[:max_rows]
                else:
                    fetched = cur.fetchall()
                    truncated = False
                rows = [list(r) for r in fetched]
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        return QueryResult(
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=round(elapsed_ms, 3),
        )

    def explain(self, sql: str) -> list[str]:
        res = self.execute(f"EXPLAIN (FORMAT TEXT) {sql}")
        return [str(r[0]) for r in res.rows]

    def list_tables(self, include_internal: bool = False) -> list[str]:
        res = self.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename"
        )
        names = [str(r[0]) for r in res.rows]
        if not include_internal:
            names = [n for n in names if not n.startswith("agentq_")]
        return names

    def table_info(self, table: str) -> list[dict[str, Any]]:
        res = self.execute(
            "SELECT ordinal_position - 1, column_name, data_type, is_nullable "
            "FROM information_schema.columns WHERE table_schema = 'public' AND table_name = %s "
            "ORDER BY ordinal_position",
            (table,),
        )
        return [
            {
                "cid": r[0],
                "name": r[1],
                "type": r[2],
                "notnull": r[3] == "NO",
                "default": None,
                "pk": False,
            }
            for r in res.rows
        ]

    def foreign_keys(self, table: str) -> list[dict[str, Any]]:
        return []

    def row_count(self, table: str) -> int:
        safe_table = table.replace('"', '""')
        res = self.execute(f'SELECT COUNT(*) FROM "{safe_table}"', max_rows=1)
        return int(res.rows[0][0]) if res.rows else 0

    def close(self) -> None:
        return None

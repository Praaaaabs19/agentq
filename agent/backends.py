"""DirectBackend (raw SQLite) and AgentQBackend (gateway) for fair evaluation."""

from __future__ import annotations

import sqlite3
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import httpx

from agentq.cache.schema_facts import SchemaFactsStore
from agentq.engine.adapter import QueryTimeoutError, SQLiteAdapter
from agentq.planner.cost import CostEstimator


class QueryBackend(ABC):
    """Unified interface for DirectBackend and AgentQBackend."""

    name: str
    supports_schema_tool: bool = False

    @abstractmethod
    def run_sql(
        self,
        sql: str,
        *,
        mode: str = "explore",
        intent: str = "",
        what_if_statements: list[str] | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        """Execute a probe and return normalized telemetry + result dict."""

    def get_schema(self, table: str | None = None) -> dict[str, Any]:
        """Optional schema summary tool (AgentQBackend only)."""
        raise NotImplementedError("Schema tool not supported on DirectBackend")


class DirectBackend(QueryBackend):
    """Baseline backend: sends raw SQL straight to SQLite without caching, sampling, or hints."""

    name = "direct"
    supports_schema_tool = False

    def __init__(self, db_path: Path, timeout_s: float = 30.0) -> None:
        self.db_path = Path(db_path)
        self.timeout_s = timeout_s
        self.adapter = SQLiteAdapter(self.db_path, read_only=True)
        self._facts = SchemaFactsStore()
        self._facts.build_from_adapter(self.adapter)
        self._cost = CostEstimator(self.adapter, self._facts)

    def run_sql(
        self,
        sql: str,
        *,
        mode: str = "explore",
        intent: str = "",
        what_if_statements: list[str] | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not sql.strip():
            return {
                "status": "error",
                "error": "Empty SQL query (DirectBackend has no schema-question handler).",
                "result": {"columns": [], "rows": [], "row_count": 0},
                "route": "direct",
                "label": "exact",
                "cost": {"elapsed_ms": 0.0, "db_queries": 0, "actual_rows_scanned": 0},
            }

        if what_if_statements:
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("BEGIN")
                for stmt in what_if_statements:
                    conn.execute(stmt)
                cur = conn.execute(sql)
                cols = [d[0] for d in (cur.description or [])]
                rows = [list(r) for r in cur.fetchmany(1000)]
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                est = self._cost.estimate(sql)
                return {
                    "status": "ok",
                    "result": {
                        "columns": cols,
                        "rows": rows,
                        "row_count": len(rows),
                        "truncated": False,
                    },
                    "route": "direct",
                    "label": "exact",
                    "cost": {
                        "elapsed_ms": round(elapsed_ms, 3),
                        "db_queries": 1 + len(what_if_statements),
                        "actual_rows_scanned": max(est.estimated_rows_scanned, len(rows)),
                    },
                }
            except QueryTimeoutError as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return {
                    "status": "timeout",
                    "error": str(exc),
                    "result": {"columns": [], "rows": [], "row_count": 0},
                    "route": "direct",
                    "label": "exact",
                    "cost": {
                        "elapsed_ms": round(elapsed_ms, 3),
                        "db_queries": 1,
                        "actual_rows_scanned": 0,
                    },
                }
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return {
                    "status": "error",
                    "error": str(exc),
                    "result": {"columns": [], "rows": [], "row_count": 0},
                    "route": "direct",
                    "label": "exact",
                    "cost": {
                        "elapsed_ms": round(elapsed_ms, 3),
                        "db_queries": 1,
                        "actual_rows_scanned": 0,
                    },
                }
            finally:
                conn.rollback()
                conn.close()

        try:
            est = self._cost.estimate(sql)
            res = self.adapter.execute(sql, max_rows=1000, timeout_s=self.timeout_s)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "status": "ok",
                "result": {
                    "columns": res.columns,
                    "rows": res.rows,
                    "row_count": res.row_count,
                    "truncated": res.truncated,
                },
                "route": "direct",
                "label": "exact",
                "cost": {
                    "elapsed_ms": round(elapsed_ms, 3),
                    "db_queries": 1,
                    "actual_rows_scanned": max(est.estimated_rows_scanned, res.row_count),
                },
            }
        except QueryTimeoutError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "status": "timeout",
                "error": str(exc),
                "result": {"columns": [], "rows": [], "row_count": 0},
                "route": "direct",
                "label": "exact",
                "cost": {
                    "elapsed_ms": round(elapsed_ms, 3),
                    "db_queries": 1,
                    "actual_rows_scanned": 0,
                },
            }
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "status": "error",
                "error": str(exc),
                "result": {"columns": [], "rows": [], "row_count": 0},
                "route": "direct",
                "label": "exact",
                "cost": {
                    "elapsed_ms": round(elapsed_ms, 3),
                    "db_queries": 1,
                    "actual_rows_scanned": 0,
                },
            }


class AgentQBackend(QueryBackend):
    """AgentQ gateway backend via HTTP URL or FastAPI TestClient."""

    name = "agentq"
    supports_schema_tool = True

    def __init__(
        self, base_url: str | None = None, client: Any = None, timeout_s: float = 30.0
    ) -> None:
        self.base_url = base_url.rstrip("/") if base_url else None
        self._client = client
        self.timeout_s = timeout_s

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._client is not None:
            return self._client.post(path, json=payload).json()
        assert self.base_url is not None
        with httpx.Client(timeout=60.0) as hc:
            return hc.post(f"{self.base_url}{path}", json=payload).json()

    def _get(self, path: str) -> dict[str, Any]:
        if self._client is not None:
            return self._client.get(path).json()
        assert self.base_url is not None
        with httpx.Client(timeout=30.0) as hc:
            return hc.get(f"{self.base_url}{path}").json()

    def run_sql(
        self,
        sql: str,
        *,
        mode: str = "explore",
        intent: str = "",
        what_if_statements: list[str] | None = None,
        session_id: str = "default",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "sql": sql,
            "intent": intent,
            "mode": mode,
            "session_id": session_id,
            "options": {"timeout_s": self.timeout_s},
        }
        if what_if_statements:
            payload["what_if"] = {"statements": what_if_statements}
        return self._post("/probe", payload)

    def get_schema(self, table: str | None = None) -> dict[str, Any]:
        if table:
            return self._get(f"/schema/{table}")
        return self._get("/schema")

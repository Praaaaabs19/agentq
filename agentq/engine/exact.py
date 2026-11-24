"""Exact query execution engine."""

from __future__ import annotations

from agentq.engine.adapter import DBAdapter, QueryResult
from agentq.planner.cost import CostEstimator


class ExactEngine:
    """Execute queries directly against the database with timeout and row cap."""

    def __init__(self, adapter: DBAdapter, cost_estimator: CostEstimator) -> None:
        self.adapter = adapter
        self.cost_estimator = cost_estimator

    def run(
        self,
        sql: str,
        max_rows: int = 1000,
        timeout_s: float = 30.0,
    ) -> QueryResult:
        """Run an exact SQL query and populate estimated/actual rows scanned."""
        est = self.cost_estimator.estimate(sql)
        result = self.adapter.execute(sql, max_rows=max_rows, timeout_s=timeout_s)
        result.estimated_rows_scanned = est.estimated_rows_scanned
        result.actual_rows_scanned = max(est.estimated_rows_scanned, result.row_count)
        return result

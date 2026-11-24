"""Build uniform ProbeResponse envelopes."""

from __future__ import annotations

from typing import Literal

from agentq.api.models import (
    ApproximationBlock,
    CostBlock,
    Hint,
    ProbeResponse,
    ResultBlock,
)
from agentq.engine.adapter import QueryResult


def build_ok_response(
    *,
    query_result: QueryResult,
    label: Literal[
        "exact",
        "approximate",
        "sandbox",
        "cached-exact",
        "cached-approximate",
        "schema",
    ],
    route: Literal["cache", "sample", "exact", "sandbox", "partial-cache", "schema"],
    db_queries: int,
    elapsed_ms: float,
    planner_note: str | None = None,
    approximation: ApproximationBlock | None = None,
    hints: list[Hint] | None = None,
) -> ProbeResponse:
    """Build a successful ProbeResponse."""
    return ProbeResponse(
        status="ok",
        result=ResultBlock(
            columns=query_result.columns,
            rows=query_result.rows,
            row_count=query_result.row_count,
            truncated=query_result.truncated,
        ),
        label=label,
        approximation=approximation,
        route=route,
        planner_note=planner_note,
        cost=CostBlock(
            estimated_rows_scanned=query_result.estimated_rows_scanned,
            actual_rows_scanned=query_result.actual_rows_scanned,
            elapsed_ms=round(elapsed_ms, 3),
            db_queries=db_queries,
        ),
        hints=hints or [],
    )


def build_error_response(
    *,
    hints: list[Hint],
    elapsed_ms: float = 0.0,
    db_queries: int = 0,
    route: Literal["cache", "sample", "exact", "sandbox", "partial-cache", "schema"] = "exact",
    planner_note: str | None = None,
) -> ProbeResponse:
    """Build an error ProbeResponse with actionable hints."""
    return ProbeResponse(
        status="error",
        result=ResultBlock(),
        label="exact",
        route=route,
        planner_note=planner_note,
        cost=CostBlock(
            estimated_rows_scanned=0,
            actual_rows_scanned=0,
            elapsed_ms=round(elapsed_ms, 3),
            db_queries=db_queries,
        ),
        hints=hints,
    )

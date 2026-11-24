"""Pydantic v2 request and response models for AgentQ."""

from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


class ProbeOptions(BaseModel):
    """Per-probe execution options."""

    sample_rate: float = Field(default=0.05, gt=0.0, le=1.0)
    max_rows: int = Field(default=1000, ge=1, le=100_000)
    timeout_s: float = Field(default=30.0, gt=0.0, le=300.0)
    auto_fix: bool = False


class WhatIfSpec(BaseModel):
    """What-if statements to apply inside an isolated sandbox."""

    statements: list[str] = Field(default_factory=list)


class ProbeRequest(BaseModel):
    """Request payload for POST /probe."""

    sql: str = ""
    intent: str = ""
    mode: Literal["explore", "exact", "what-if"] = "explore"
    session_id: str = "default"
    options: ProbeOptions = Field(default_factory=ProbeOptions)
    what_if: WhatIfSpec | None = None


class ResultBlock(BaseModel):
    """Tabular result block."""

    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False


class ApproximationBlock(BaseModel):
    """Approximation metadata and confidence intervals."""

    sample_rate: float
    rows_sampled: int
    ci_95: dict[str, Any] = Field(default_factory=dict)
    low_confidence_groups: list[str] = Field(default_factory=list)


class CostBlock(BaseModel):
    """Cost and latency telemetry for a probe."""

    estimated_rows_scanned: int = 0
    actual_rows_scanned: int = 0
    elapsed_ms: float = 0.0
    db_queries: int = 0


class Hint(BaseModel):
    """Actionable hint or error suggestion for the agent."""

    kind: str
    message: str
    suggestion: str | None = None


class ProbeResponse(BaseModel):
    """Uniform response envelope for all probes (including errors)."""

    status: Literal["ok", "error"]
    result: ResultBlock = Field(default_factory=ResultBlock)
    label: Literal[
        "exact",
        "approximate",
        "sandbox",
        "cached-exact",
        "cached-approximate",
        "schema",
    ] = "exact"
    approximation: ApproximationBlock | None = None
    route: Literal["cache", "sample", "exact", "sandbox", "partial-cache", "schema"] = "exact"
    planner_note: str | None = None
    cost: CostBlock = Field(default_factory=CostBlock)
    hints: list[Hint] = Field(default_factory=list)
    probe_id: str = Field(default_factory=lambda: str(uuid4()))


class HealthResponse(BaseModel):
    """Health check response."""

    status: str
    db_backend: str
    tables: int
    version: str

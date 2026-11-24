"""FastAPI application for AgentQ."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException

from agentq import __version__
from agentq.api.models import HealthResponse, Hint, ProbeRequest, ProbeResponse
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.config import Settings, get_settings
from agentq.engine.adapter import DBAdapter, QueryTimeoutError, SQLiteAdapter
from agentq.engine.exact import ExactEngine
from agentq.feedback.responder import build_error_response, build_ok_response
from agentq.metrics.recorder import MetricsRecorder, ProbeMetric
from agentq.planner.cost import CostEstimator


@dataclass
class AppState:
    """Shared runtime state attached to FastAPI app.state."""

    settings: Settings
    adapter: DBAdapter
    schema_facts: SchemaFactsStore
    cost_estimator: CostEstimator
    exact_engine: ExactEngine
    metrics: MetricsRecorder


def create_adapter(settings: Settings) -> DBAdapter:
    """Instantiate configured database adapter."""
    if settings.db_backend == "sqlite":
        return SQLiteAdapter(settings.db_path, read_only=True)
    raise NotImplementedError(f"Unsupported db_backend: {settings.db_backend}")


def build_state(settings: Settings | None = None) -> AppState:
    """Build runtime state (adapter, schema facts, engines, metrics)."""
    cfg = settings or get_settings()
    adapter = create_adapter(cfg)
    schema_facts = SchemaFactsStore()
    schema_facts.build_from_adapter(adapter)
    cost_estimator = CostEstimator(adapter, schema_facts)
    exact_engine = ExactEngine(adapter, cost_estimator)
    metrics = MetricsRecorder(log_path=cfg.log_path)
    return AppState(
        settings=cfg,
        adapter=adapter,
        schema_facts=schema_facts,
        cost_estimator=cost_estimator,
        exact_engine=exact_engine,
        metrics=metrics,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    state = build_state()
    app.state.agentq = state
    try:
        yield
    finally:
        state.adapter.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create FastAPI app; optional settings override for tests."""
    if settings is not None:
        @asynccontextmanager
        async def _test_lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
            state = build_state(settings)
            app_instance.state.agentq = state
            try:
                yield
            finally:
                state.adapter.close()

        application = FastAPI(title="AgentQ Gateway", version=__version__, lifespan=_test_lifespan)
    else:
        application = FastAPI(title="AgentQ Gateway", version=__version__, lifespan=lifespan)

    @application.get("/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        st: AppState = application.state.agentq
        return HealthResponse(
            status="ok",
            db_backend=st.settings.db_backend,
            tables=len(st.schema_facts.table_names()),
            version=__version__,
        )

    @application.get("/schema")
    def get_schema() -> dict[str, Any]:
        st: AppState = application.state.agentq
        tables = st.schema_facts.get_all()
        return {
            "table_count": len(tables),
            "tables": {name: fact.to_dict() for name, fact in tables.items()},
        }

    @application.get("/schema/{table}")
    def get_table_schema(table: str) -> dict[str, Any]:
        st: AppState = application.state.agentq
        fact = st.schema_facts.get_table(table)
        if fact is None:
            raise HTTPException(
                status_code=404,
                detail={
                    "message": f"Unknown table '{table}'",
                    "available_tables": st.schema_facts.table_names(),
                },
            )
        return fact.to_dict()

    @application.post("/explain")
    def explain_probe(req: ProbeRequest) -> dict[str, Any]:
        st: AppState = application.state.agentq
        est = st.cost_estimator.estimate(req.sql)
        return {
            "estimated_rows_scanned": est.estimated_rows_scanned,
            "tables_touched": est.tables_touched,
            "uses_full_scan": est.uses_full_scan,
            "plan": est.plan_lines,
        }

    @application.post("/probe", response_model=ProbeResponse)
    def probe(req: ProbeRequest) -> ProbeResponse:
        st: AppState = application.state.agentq
        t0 = time.perf_counter()
        try:
            qr = st.exact_engine.run(
                req.sql,
                max_rows=req.options.max_rows,
                timeout_s=req.options.timeout_s,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            resp = build_ok_response(
                query_result=qr,
                label="exact",
                route="exact",
                db_queries=1,
                elapsed_ms=elapsed_ms,
                planner_note="Exact execution",
            )
        except QueryTimeoutError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            resp = build_error_response(
                hints=[
                    Hint(
                        kind="timeout",
                        message=str(exc),
                        suggestion="Add a WHERE filter, LIMIT, or use mode='explore'.",
                    )
                ],
                elapsed_ms=elapsed_ms,
                db_queries=1,
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            resp = build_error_response(
                hints=[Hint(kind="db_error", message=str(exc))],
                elapsed_ms=elapsed_ms,
                db_queries=1,
            )

        st.metrics.record(
            ProbeMetric(
                probe_id=resp.probe_id,
                session_id=req.session_id,
                mode=req.mode,
                status=resp.status,
                route=resp.route,
                label=resp.label,
                elapsed_ms=resp.cost.elapsed_ms,
                db_queries=resp.cost.db_queries,
                estimated_rows_scanned=resp.cost.estimated_rows_scanned,
                actual_rows_scanned=resp.cost.actual_rows_scanned,
            )
        )
        return resp

    @application.get("/metrics")
    def get_metrics() -> dict[str, Any]:
        st: AppState = application.state.agentq
        return st.metrics.summary()

    @application.get("/metrics/{session_id}")
    def get_session_metrics(session_id: str) -> dict[str, Any]:
        st: AppState = application.state.agentq
        return st.metrics.summary(session_id=session_id)

    return application


app = create_app()

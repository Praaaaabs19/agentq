"""FastAPI application for AgentQ."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agentq import __version__
from agentq.api.models import HealthResponse, ProbeRequest, ProbeResponse
from agentq.cache.base import CacheBackend
from agentq.cache.fragment_store import FragmentStore
from agentq.cache.memory import MemoryCache
from agentq.cache.redis_cache import RedisCache
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.config import Settings, get_settings
from agentq.engine.adapter import DBAdapter, PostgresAdapter, SQLiteAdapter
from agentq.engine.approximate import ApproximateEngine
from agentq.engine.exact import ExactEngine
from agentq.metrics.recorder import MetricsRecorder, ProbeMetric
from agentq.planner.cost import CostEstimator
from agentq.planner.planner import QueryPlanner
from agentq.sandbox.manager import SandboxManager


class CacheInvalidateRequest(BaseModel):
    """Optional table filter for cache invalidation."""

    table: str | None = None


@dataclass
class AppState:
    """Shared runtime state attached to FastAPI app.state."""

    settings: Settings
    adapter: DBAdapter
    schema_facts: SchemaFactsStore
    cache: CacheBackend
    fragment_store: FragmentStore
    cost_estimator: CostEstimator
    exact_engine: ExactEngine
    approx_engine: ApproximateEngine | None
    sandbox_manager: SandboxManager
    planner: QueryPlanner
    metrics: MetricsRecorder


def create_adapter(settings: Settings) -> DBAdapter:
    """Instantiate configured database adapter."""
    if settings.db_backend == "sqlite":
        return SQLiteAdapter(settings.db_path, read_only=True)
    if settings.db_backend == "postgres":
        if not settings.postgres_dsn:
            raise ValueError("AGENTQ_POSTGRES_DSN is required when db_backend=postgres")
        return PostgresAdapter(settings.postgres_dsn)
    raise NotImplementedError(f"Unsupported db_backend: {settings.db_backend}")


def create_cache(settings: Settings) -> CacheBackend:
    """Instantiate configured cache backend."""
    if settings.cache_backend == "redis":
        if not settings.redis_url:
            raise ValueError("AGENTQ_REDIS_URL is required when cache_backend=redis")
        return RedisCache(settings.redis_url, default_ttl_s=settings.cache_ttl_s)
    return MemoryCache(max_bytes=settings.cache_max_bytes, default_ttl_s=settings.cache_ttl_s)


def build_state(settings: Settings | None = None) -> AppState:
    """Build runtime state (adapter, schema facts, cache, planner, metrics)."""
    cfg = settings or get_settings()
    adapter = create_adapter(cfg)
    schema_facts = SchemaFactsStore()
    schema_facts.build_from_adapter(adapter)
    cache = create_cache(cfg)
    fragment_store = FragmentStore(
        max_rows=cfg.max_materialized_rows, ttl_s=cfg.cache_ttl_s
    )
    cost_estimator = CostEstimator(adapter, schema_facts)
    exact_engine = ExactEngine(adapter, cost_estimator)
    approx_engine = ApproximateEngine(adapter, schema_facts, cost_estimator)
    sandbox_manager = SandboxManager(cfg.db_path, cost_estimator)
    planner = QueryPlanner(
        settings=cfg,
        adapter=adapter,
        cache=cache,
        fragment_store=fragment_store,
        schema_facts=schema_facts,
        cost_estimator=cost_estimator,
        exact_engine=exact_engine,
        approx_engine=approx_engine,
        sandbox_manager=sandbox_manager,
    )
    metrics = MetricsRecorder(log_path=cfg.log_path)
    return AppState(
        settings=cfg,
        adapter=adapter,
        schema_facts=schema_facts,
        cache=cache,
        fragment_store=fragment_store,
        cost_estimator=cost_estimator,
        exact_engine=exact_engine,
        approx_engine=approx_engine,
        sandbox_manager=sandbox_manager,
        planner=planner,
        metrics=metrics,
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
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
        async def _test_lifespan(app_instance: FastAPI) -> AsyncGenerator[None, None]:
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
        resp = st.planner.handle_probe(req)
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

    @application.post("/cache/invalidate")
    def invalidate_cache(req: CacheInvalidateRequest | None = None) -> dict[str, Any]:
        st: AppState = application.state.agentq
        table = req.table if req else None
        removed = st.cache.invalidate(table=table)
        removed += st.fragment_store.invalidate(table=table)
        return {"invalidated": removed, "table": table, "stats": st.cache.stats()}

    @application.get("/metrics")
    def get_metrics() -> dict[str, Any]:
        st: AppState = application.state.agentq
        return {**st.metrics.summary(), "cache": st.cache.stats()}

    @application.get("/metrics/{session_id}")
    def get_session_metrics(session_id: str) -> dict[str, Any]:
        st: AppState = application.state.agentq
        return st.metrics.summary(session_id=session_id)

    return application


app = create_app()

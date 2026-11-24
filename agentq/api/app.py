"""FastAPI application for AgentQ."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException

from agentq import __version__
from agentq.api.models import HealthResponse
from agentq.cache.schema_facts import SchemaFactsStore
from agentq.config import Settings, get_settings
from agentq.engine.adapter import DBAdapter, SQLiteAdapter


@dataclass
class AppState:
    """Shared runtime state attached to FastAPI app.state."""

    settings: Settings
    adapter: DBAdapter
    schema_facts: SchemaFactsStore


def create_adapter(settings: Settings) -> DBAdapter:
    """Instantiate configured database adapter."""
    if settings.db_backend == "sqlite":
        return SQLiteAdapter(settings.db_path, read_only=True)
    raise NotImplementedError(f"Unsupported db_backend: {settings.db_backend}")


def build_state(settings: Settings | None = None) -> AppState:
    """Build runtime state (adapter + schema facts)."""
    cfg = settings or get_settings()
    adapter = create_adapter(cfg)
    schema_facts = SchemaFactsStore()
    schema_facts.build_from_adapter(adapter)
    return AppState(settings=cfg, adapter=adapter, schema_facts=schema_facts)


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

    return application


app = create_app()

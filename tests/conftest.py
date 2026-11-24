"""Shared pytest fixtures for AgentQ tests."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agentq.api.app import create_app
from agentq.config import Settings
from agentq.engine.adapter import SQLiteAdapter

SF01_DB_PATH = Path("data/tpch_sf0_1.sqlite")


@pytest.fixture(scope="session")
def tpch_db_path() -> Path:
    if not SF01_DB_PATH.exists():
        pytest.skip(f"{SF01_DB_PATH} not found. Run `make data-small` first.")
    return SF01_DB_PATH


@pytest.fixture(scope="session")
def sqlite_adapter(tpch_db_path: Path) -> SQLiteAdapter:
    return SQLiteAdapter(tpch_db_path, read_only=True)


@pytest.fixture(scope="session")
def test_client(tpch_db_path: Path, tmp_path_factory: pytest.TempPathFactory):
    log_file = tmp_path_factory.mktemp("logs") / "probes.jsonl"
    settings = Settings(db_path=tpch_db_path, log_path=log_file)
    app = create_app(settings=settings)
    with TestClient(app) as client:
        yield client

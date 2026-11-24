"""Configuration settings for AgentQ."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTQ_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    db_backend: Literal["sqlite", "postgres"] = "sqlite"
    db_path: Path = Path("data/tpch_sf0_1.sqlite")
    postgres_dsn: str | None = None

    host: str = "127.0.0.1"
    port: int = 8000

    sample_rate: float = 0.05
    cache_backend: Literal["memory", "redis"] = "memory"
    redis_url: str | None = None
    cache_ttl_s: int = 300
    cache_max_bytes: int = 256 * 1024 * 1024
    small_table_threshold: int = 50_000
    default_max_rows: int = 1000
    default_timeout_s: float = 30.0
    max_materialized_rows: int = 200_000

    log_path: Path = Path("eval/results/probes.jsonl")
    llm_model: str = "claude-sonnet-4-20250514"

    # Ablation toggles (all enabled by default)
    enable_cache: bool = True
    enable_approx: bool = True
    enable_fragments: bool = True
    enable_hints: bool = True


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()

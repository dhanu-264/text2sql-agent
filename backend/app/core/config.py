"""Environment-driven configuration (pydantic-settings)."""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import Any, Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # `../.env` when running from backend/, `.env` when running from the repo root or /app.
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "analytics"

    migration_admin_user: str = "migration_admin"
    migration_admin_password: SecretStr
    readonly_agent_user: str = "readonly_agent"
    readonly_agent_password: SecretStr

    redis_url: str = "redis://localhost:6379/0"

    # ---- embeddings / retrieval (Phase 2) ----
    embedding_provider: Literal["local", "openai", "gemini"] = "local"
    embedding_model: str | None = None  # provider default when unset
    openai_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    retrieval_top_tables: int = Field(default=3, ge=1, le=5)
    retrieval_max_tables: int = Field(default=5, ge=1, le=8)
    retrieval_few_shot_k: int = Field(default=3, ge=1, le=10)

    # ---- LLM (Phase 4) ----
    llm_provider: Literal["openai", "gemini", "anthropic", "simulated"] = "openai"  # simulated = keyless DEMO mode
    llm_model: str | None = None  # provider default when unset
    anthropic_api_key: SecretStr | None = None
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    llm_max_tokens: int = Field(default=1500, ge=100, le=8000)
    llm_timeout_s: float = Field(default=60.0, gt=0)
    agent_max_retries: int = Field(default=3, ge=0, le=5)

    sim_latency_ms: int = Field(default=350, ge=0, le=5000)  # simulated-provider think time (demo realism)
    llm_price_input_per_mtok: float | None = Field(default=None, ge=0)   # USD per 1M input tokens (cost reporting)
    llm_price_output_per_mtok: float | None = Field(default=None, ge=0)  # USD per 1M output tokens

    # ---- semantic cache (Phase 5) ----
    cache_enabled: bool = True
    cache_similarity_threshold: float = Field(default=0.95, ge=0.5, le=1.0)
    cache_ttl_seconds: int = Field(default=86_400, ge=1)
    cache_max_entries: int = Field(default=500, ge=1, le=5000)
    cache_namespace: str = "v1"  # bump to invalidate everything (schema/data changed)

    # ---- API (Phase 5) ----
    cors_origins: str = "http://localhost:5173,http://localhost:8080"  # comma-separated
    rate_limit_per_minute: int = Field(default=30, ge=0)               # per client IP; 0 disables
    trust_proxy_headers: bool = False                                  # honour X-Forwarded-For (behind nginx)
    max_concurrent_queries: int = Field(default=8, ge=1, le=100)
    queue_wait_seconds: float = Field(default=10.0, gt=0)              # max wait for a free slot before 503
    api_keepalive_seconds: float = Field(default=10.0, gt=0)
    api_request_timeout_seconds: float = Field(default=120.0, gt=0)
    benchmark_report_path: str = "reports/benchmark.json"              # served by GET /api/benchmark
    admin_token: SecretStr | None = None                               # enables DELETE /api/cache

    # ---- sandbox (Phase 3) ----
    sandbox_statement_timeout_ms: int = Field(default=5000, ge=100, le=30_000)
    sandbox_max_rows: int = Field(default=500, ge=1, le=5000)
    sandbox_pool_size: int = Field(default=10, ge=1, le=50)

    seed: int = 42
    seed_end_date: date = date(2026, 11, 30)
    seed_scale: float = Field(default=1.0, gt=0, le=10)

    log_level: str = "INFO"

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def conninfo(self, role: Literal["admin", "readonly"] = "readonly") -> dict[str, Any]:
        """psycopg keyword arguments for the requested database role."""
        if role == "admin":
            user, password = self.migration_admin_user, self.migration_admin_password
        else:
            user, password = self.readonly_agent_user, self.readonly_agent_password
        return {
            "host": self.postgres_host,
            "port": self.postgres_port,
            "dbname": self.postgres_db,
            "user": user,
            "password": password.get_secret_value(),
            "connect_timeout": 10,
            "application_name": f"t2s-{role}",
            "options": "-c client_encoding=UTF8",
        }


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment

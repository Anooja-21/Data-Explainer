"""
Centralized application configuration.

All values are overridable via environment variables (see .env.example).
Sensible local-dev defaults are provided so the app boots with zero config,
but production deployments MUST override SECRET_KEY, DATABASE_URL,
ANTHROPIC_API_KEY, and the S3_* variables.
"""
from __future__ import annotations

import os
from functools import lru_cache


def _bool(val: str | None, default: bool = False) -> bool:
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


class Settings:
    # --- General ---
    APP_NAME: str = "Data Explainer API"
    API_V1_PREFIX: str = "/api/v1"
    ENV: str = os.getenv("ENV", "development")
    DEBUG: bool = _bool(os.getenv("DEBUG"), default=True)

    # --- Database ---
    # Defaults to a local SQLite file so the project runs with no external
    # services. Set DATABASE_URL to a Postgres DSN in production, e.g.:
    # postgresql+psycopg2://user:pass@host:5432/data_explainer
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL", "sqlite:///./data_explainer.db"
    )

    # --- Auth / JWT ---
    SECRET_KEY: str = os.getenv("SECRET_KEY", "dev-only-insecure-secret-change-me")
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = int(
        os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60")
    )
    REFRESH_TOKEN_EXPIRE_DAYS: int = int(os.getenv("REFRESH_TOKEN_EXPIRE_DAYS", "30"))

    # --- File Upload limits (bytes) ---
    FREE_TIER_MAX_UPLOAD_BYTES: int = int(
        os.getenv("FREE_TIER_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024))
    )
    PRO_TIER_MAX_UPLOAD_BYTES: int = int(
        os.getenv("PRO_TIER_MAX_UPLOAD_BYTES", str(100 * 1024 * 1024))
    )
    MAX_PROFILED_COLUMNS: int = int(os.getenv("MAX_PROFILED_COLUMNS", "200"))

    # --- Storage ---
    # STORAGE_BACKEND: "local" | "s3"
    STORAGE_BACKEND: str = os.getenv("STORAGE_BACKEND", "local")
    LOCAL_STORAGE_DIR: str = os.getenv("LOCAL_STORAGE_DIR", "./storage/uploads")
    S3_BUCKET: str = os.getenv("S3_BUCKET", "data-explainer-uploads")
    S3_REGION: str = os.getenv("S3_REGION", "us-east-1")
    AWS_ACCESS_KEY_ID: str | None = os.getenv("AWS_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY: str | None = os.getenv("AWS_SECRET_ACCESS_KEY")

    # --- Async processing ---
    # When True, /datasets/upload enqueues a Celery task and returns
    # immediately with status="processing"; the client is expected to poll
    # GET /datasets/{id}/jobs/{job_id}. When False (default), the analysis
    # pipeline runs synchronously inside the request so it matches the
    # bundled frontend, which does not poll job status.
    ASYNC_PROCESSING: bool = _bool(os.getenv("ASYNC_PROCESSING"), default=False)
    CELERY_BROKER_URL: str = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
    CELERY_RESULT_BACKEND: str = os.getenv(
        "CELERY_RESULT_BACKEND", "redis://localhost:6379/1"
    )

    # --- AI / Claude ---
    ANTHROPIC_API_KEY: str | None = os.getenv("ANTHROPIC_API_KEY")
    ANTHROPIC_MODEL: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-6")
    # If no API key is configured (e.g. local dev/tests), fall back to a
    # deterministic, purely-computed narrative generator instead of calling
    # the Anthropic API. This keeps the endpoint fully functional offline.
    AI_FALLBACK_TO_TEMPLATES: bool = _bool(
        os.getenv("AI_FALLBACK_TO_TEMPLATES"), default=True
    )

    # --- CORS ---
    CORS_ORIGINS: list[str] = [
        o.strip()
        for o in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:3000").split(",")
        if o.strip()
    ]


@lru_cache
def get_settings() -> Settings:
    return Settings()

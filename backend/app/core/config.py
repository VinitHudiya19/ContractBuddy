"""
Application configuration.

Everything comes from the environment (pydantic-settings), with defaults that
let the app run on a clean checkout. See `.env.example`.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent

# Resolve paths from the checkout. The root file overrides the legacy backend file.
_ENV_FILES = (_BACKEND_DIR / ".env", _REPO_ROOT / ".env")

VectorStoreName = Literal["auto", "qdrant", "sql"]
_EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
_RERANKER_MODEL = "cross-encoder/ms-marco-MiniLM-L-6-v2"
_EMBED_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
_RERANKER_REVISION = "c5ee24cb16019beea0893ab7796b1df96625c6b8"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=_ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # ---- App ----
    app_env: str = "development"
    log_level: str = "INFO"
    app_name: str = "Contract Buddy"

    # ---- Infrastructure ----
    database_url: str = "sqlite+aiosqlite:///./contractbuddy.db"
    redis_url: str = ""
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str | None = None
    qdrant_collection: str = "document_chunks"
    # auto = use Qdrant when reachable, else the built-in SQL vector store.
    vector_store: VectorStoreName = "sql"

    # ---- Auth ----
    jwt_secret: str = "change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7

    # ---- CORS ----
    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000"
    )

    # ---- Uploads & Storage Quota ----
    max_upload_size_mb: int = 20
    user_storage_quota_mb: int = 100
    upload_dir: str = "storage"

    # ---- Ingestion ----
    ingestion_max_retries: int = Field(default=3, ge=1, le=10)

    # ---- Models ----
    local_embed_model: str = _EMBED_MODEL
    local_embed_revision: str | None = None
    embedding_dim: int = 384
    reranker_model: str = _RERANKER_MODEL
    reranker_revision: str | None = None

    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 2

    # ---- Retrieval tuning ----
    chunk_tokens: int = Field(default=220, ge=30, le=800)
    chunk_overlap_tokens: int = Field(default=24, ge=0, le=200)
    vector_top_k: int = Field(default=25, ge=1, le=100)
    keyword_top_k: int = Field(default=25, ge=1, le=100)
    rerank_top_k: int = Field(default=5, ge=1, le=12)
    rerank_enabled: bool = True
    context_chars: int = Field(default=12_000, ge=1000, le=40_000)

    # ---- Rate limiting ----
    rate_limit_requests: int = 60
    rate_limit_window_seconds: int = 60
    rate_limit_fail_closed: bool = False

    @model_validator(mode="after")
    def _pin_model_revisions(self) -> Settings:
        self.local_embed_revision = self._model_revision(
            "LOCAL_EMBED_REVISION",
            self.local_embed_revision,
            _EMBED_REVISION if self.local_embed_model == _EMBED_MODEL else "",
        )
        if self.rerank_enabled:
            self.reranker_revision = self._model_revision(
                "RERANKER_REVISION",
                self.reranker_revision,
                _RERANKER_REVISION if self.reranker_model == _RERANKER_MODEL else "",
            )
        return self

    @staticmethod
    def _model_revision(name: str, value: str | None, default: str) -> str:
        revision = (value or "").strip() or default
        if not re.fullmatch(r"[0-9a-fA-F]{40}", revision):
            raise ValueError(f"{name} must be a full Hugging Face model commit SHA.")
        return revision.lower()

    @field_validator("cors_origins")
    @classmethod
    def _strip_origins(cls, v: str) -> str:
        return v.strip()

    @model_validator(mode="after")
    def _reject_insecure_production_defaults(self) -> Settings:
        """Don't let production start with the dev defaults still in place."""
        if not self.is_production:
            return self

        problems = []
        if len(self.jwt_secret) < 32 or self.jwt_secret.startswith("change-me"):
            problems.append("JWT_SECRET must be a random secret of at least 32 characters")
        if "*" in self.cors_origin_list:
            problems.append("CORS_ORIGINS contains '*'; list your real frontend origin")
        if self.is_sqlite or self.vector_store != "qdrant":
            problems.append("Configure PostgreSQL and set VECTOR_STORE=qdrant")
        if not self.redis_url:
            problems.append("Set REDIS_URL to enforce rate limits and token revocation")
        if problems:
            raise ValueError(
                "Refusing to start with APP_ENV=production:\n  - " + "\n  - ".join(problems)
            )
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def resolved_database_url(self) -> str:
        """
        Same database no matter where the process was started from.

        A relative SQLite path (`sqlite+aiosqlite:///./app.db`) resolves against
        the current working directory, which silently creates a second, empty
        database when the app is launched from a different folder. Anchor it to
        the backend package instead.
        """
        url = self.database_url
        prefix, sep, path = url.partition(":///")
        if not sep or not prefix.startswith("sqlite") or path.startswith("/"):
            return url
        if path == ":memory:" or path.startswith(":memory:"):
            return url
        return f"{prefix}:///{(_BACKEND_DIR / path).resolve().as_posix()}"

    @property
    def upload_path(self) -> Path:
        """Absolute directory for private files and upload staging."""
        path = Path(self.upload_dir)
        if not path.is_absolute():
            path = _BACKEND_DIR / path
        return path

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def user_storage_quota_bytes(self) -> int:
        return self.user_storage_quota_mb * 1024 * 1024


settings = Settings()

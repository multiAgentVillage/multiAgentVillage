"""Shared process settings; container values are supplied by Compose."""
import ipaddress
from urllib.parse import urlsplit
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"), env_file_encoding="utf-8", extra="ignore"
    )
    app_env: str = "development"
    web_auth_enabled: bool = False
    web_auth_origin: str = "http://127.0.0.1:5173"
    web_admin_hash: SecretStr = SecretStr("")
    web_teacher_hash: SecretStr = SecretStr("")
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = "campus"
    postgres_password: SecretStr = SecretStr("campus_dev_password")
    postgres_db: str = "campus"
    database_url: SecretStr | None = None
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    worker_poll_interval_seconds: float = Field(default=0.25, gt=0)
    health_timeout_seconds: float = Field(default=3.0, gt=0)
    event_stream: str = Field(default="campus:events", min_length=1)
    consumer_retry_idle_ms: int = Field(default=1000, ge=100)
    consumer_reconcile_interval_seconds: float = Field(default=3.0, gt=0)

    # --- Stage 3/4 LLM & 25-agent concurrency settings (backend-only; never expose via VITE_*) ---
    byok_enabled: bool = False
    byok_origin: str = "http://127.0.0.1:5173"
    byok_trusted_proxy_ips: str = ""
    byok_internal_url: str = "http://127.0.0.1:8000"
    byok_service_token: SecretStr = SecretStr("")
    llm_enabled: bool = False
    llm_provider: Literal["openai_compatible"] = "openai_compatible"
    llm_base_url: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=20.0, gt=0)
    llm_max_retries: int = Field(default=1, ge=0, le=5)
    llm_max_concurrency: int = Field(default=8, ge=1, le=64)
    decision_worker_concurrency: int | None = Field(default=None, ge=1, le=128)
    decision_job_lease_seconds: int = Field(default=60, ge=5, le=600)

    # --- Stage 4 DB pool & batch throughput calibration ---
    db_pool_size: int = Field(default=10, ge=2, le=64)
    db_max_overflow: int = Field(default=20, ge=0, le=128)
    scheduler_command_batch_size: int = Field(default=64, ge=1, le=256)
    outbox_batch_size: int = Field(default=100, ge=1, le=500)
    stream_consume_batch_size: int = Field(default=100, ge=1, le=500)

    # --- Stage 5 replay snapshot cadence (0 disables automatic snapshots) ---
    snapshot_event_interval: int = Field(default=500, ge=0, le=100000)

    # --- Stage 3 optional Embedding settings (auto-fallback to topic_overlap when disabled) ---
    embedding_enabled: bool = False
    embedding_base_url: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_model: str = ""
    embedding_timeout_seconds: float = Field(default=5.0, gt=0)
    embedding_batch_max_texts: int = Field(default=16, ge=1, le=128)

    @field_validator("database_url", mode="before")
    @classmethod
    def empty_database_url(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("decision_worker_concurrency", mode="before")
    @classmethod
    def empty_decision_worker_concurrency(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("snapshot_event_interval", mode="before")
    @classmethod
    def empty_snapshot_event_interval(cls, value: object) -> object:
        return 500 if isinstance(value, str) and not value.strip() else value

    @field_validator("database_url")
    @classmethod
    def require_asyncpg(cls, value: SecretStr | None) -> SecretStr | None:
        if value and make_url(value.get_secret_value()).drivername != "postgresql+asyncpg":
            raise ValueError("DATABASE_URL must use postgresql+asyncpg")
        return value

    @field_validator("byok_trusted_proxy_ips")
    @classmethod
    def validate_byok_trusted_proxy_ips(cls, value: str) -> str:
        entries = [part.strip() for part in value.split(",") if part.strip()]
        for entry in entries:
            net = ipaddress.ip_network(entry, strict=False)
            if net.prefixlen == 0 or not (net.is_private or net.is_loopback):
                raise ValueError(
                    f"BYOK_TRUSTED_PROXY_IPS entry must be a private or loopback IP/CIDR: {entry}"
                )
        return ",".join(entries)

    @model_validator(mode="after")
    def validate_llm_and_embedding_settings(self) -> "Settings":
        if self.web_auth_enabled:
            from app.web_password import valid_hash
            origin = urlsplit(self.web_auth_origin)
            local = origin.scheme == "http" and origin.hostname in {"127.0.0.1", "localhost", "::1"}
            if (not origin.hostname or origin.username is not None or origin.password is not None
                    or (not local and origin.scheme != "https")
                    or self.web_auth_origin != f"{origin.scheme}://{origin.netloc}"):
                raise ValueError("WEB_AUTH_ORIGIN must be an exact HTTPS origin or local loopback")
            if not all(valid_hash(h.get_secret_value()) for h in (self.web_admin_hash, self.web_teacher_hash)):
                raise ValueError("Run scripts/setup_web_accounts.py before enabling web authentication")
        if self.byok_enabled and len(self.byok_service_token.get_secret_value()) < 32:
            raise ValueError("BYOK requires an independent service token (at least 32 characters)")
        min_lease = self.llm_timeout_seconds * (1 + self.llm_max_retries)
        if self.decision_job_lease_seconds <= min_lease:
            raise ValueError(
                "DECISION_JOB_LEASE_SECONDS must be strictly greater than "
                f"LLM_TIMEOUT_SECONDS * (1 + LLM_MAX_RETRIES) ({min_lease:g}s)"
            )
        if self.llm_enabled:
            if not self.llm_base_url.strip():
                raise ValueError("LLM_BASE_URL is required when LLM_ENABLED=true")
            if not self.llm_model.strip():
                raise ValueError("LLM_MODEL is required when LLM_ENABLED=true")
        if self.embedding_enabled:
            if not self.embedding_base_url.strip():
                raise ValueError("EMBEDDING_BASE_URL is required when EMBEDDING_ENABLED=true")
            if not self.embedding_model.strip():
                raise ValueError("EMBEDDING_MODEL is required when EMBEDDING_ENABLED=true")
        return self

    @property
    def effective_worker_concurrency(self) -> int:
        if self.decision_worker_concurrency is not None:
            return self.decision_worker_concurrency
        return max(16, self.llm_max_concurrency * 2)

    @property
    def sqlalchemy_url(self) -> URL:
        if self.database_url:
            return make_url(self.database_url.get_secret_value())
        return URL.create(
            "postgresql+asyncpg", username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host, port=self.postgres_port, database=self.postgres_db,
        )

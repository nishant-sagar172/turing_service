"""The server's own settings, loaded from environment / .env via pydantic-settings.

What belongs to one client, its keys included, is in client_config.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Strongly-typed application settings.

    Values are read from environment variables, falling back to a local .env
    file. Unknown env vars are ignored so the same .env can be shared across
    tools.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "turing_service"
    environment: str = "development"
    log_level: str = "INFO"
    host: str = "0.0.0.0"
    port: int = 8005

    voice_engine_base_url: str = Field(default="https://api.bolna.ai")
    voice_engine_page_size: int = Field(
        default=1000, ge=1, le=1000, description="Calls read per page of a batch."
    )
    voice_engine_max_pages: int = Field(
        default=100, ge=1, description="Pages read of one batch."
    )
    database_url: str = Field(
        default="postgresql+asyncpg://turing:turing@localhost:5433/turing_db",
        description="Async SQLAlchemy URL for turing's own Postgres.",
    )

    admin_api_key: str = Field(
        ...,
        description="Operator credential presented in X-Admin-Key for the "
        "/v1/admin/* surface. Not a tenant identity.",
    )

    turing_public_url: str | None = Field(
        default=None,
        description="Publicly reachable base URL of this service; used as the "
        "webhook_url handed to the voice engine (…/webhooks/voice). If unset, "
        "no webhook is auto-attached (reconcile polling still works).",
    )
    voice_webhook_allowed_ips: str = Field(
        default="",
        description="Comma-separated source IPs allowed to call /webhooks/voice "
        "(Bolna publishes 13.203.39.153). Empty disables the check (dev).",
    )

    agent_sync_interval_minutes: float = Field(
        default=15.0,
        description="How often the in-process catalog sync task runs. Set to "
        "<= 0 to disable the periodic task (manual sync via admin endpoint only).",
    )
    single_call_sync_interval_minutes: float = Field(
        default=5.0,
        description="How often open single calls are polled from the voice engine "
        "(fallback for missed webhooks). Set to <= 0 to disable.",
    )
    completion_concurrency: int = Field(
        default=5,
        ge=1,
        description="Max call completions (LLM analysis + client webhook) run "
        "concurrently. Bounds background fan-out so a burst of finished calls "
        "cannot exhaust the DB connection pool or the LLM provider rate limit.",
    )
    api_key_cache_ttl_seconds: float = Field(
        default=60.0,
        description="TTL for the in-memory API-key -> tenant cache. Revocation "
        "/ suspension take effect within this window.",
    )
    client_concurrency: int = Field(
        default=10,
        ge=1,
        description="Clients whose unsent results are retried at the same time.",
    )
    open_calls_per_pass: int = Field(
        default=200,
        ge=1,
        description="Open single calls polled from the voice engine in one pass.",
    )
    calls_per_statement: int = Field(
        default=500,
        ge=1,
        description="Calls saved in one database statement.",
    )
    encryption_key: str = Field(
        ...,
        description="Fernet key (base64, 32 bytes) that encrypts the clients' own keys "
        'and secrets in client_config. Generate with: python -c "from cryptography.fernet '
        'import Fernet; print(Fernet.generate_key().decode())"',
    )

    @property
    def voice_webhook_ip_set(self) -> frozenset[str]:
        """Parsed allowlist for /webhooks/voice. Empty = check disabled."""
        return frozenset(
            ip.strip() for ip in self.voice_webhook_allowed_ips.split(",") if ip.strip()
        )


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance (single load per process)."""
    return Settings()  # type: ignore[call-arg]

"""Application configuration management for Coherent Hub.

Loads and validates environment-based settings using Pydantic Settings.
"""

from urllib.parse import parse_qsl, quote, urlencode

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Query parameters libpq accepts in a connection URI. The LiteLLM proxy rewrites
# DATABASE_URL at startup to append its own pooling hints (connection_limit,
# pool_timeout, ...), and libpq rejects any parameter it does not recognise — which
# would break every in-proxy database write. Unknown parameters are therefore dropped.
_LIBPQ_URI_PARAMS = frozenset(
    {
        "application_name",
        "channel_binding",
        "connect_timeout",
        "dbname",
        "fallback_application_name",
        "host",
        "keepalives",
        "keepalives_count",
        "keepalives_idle",
        "keepalives_interval",
        "load_balance_hosts",
        "options",
        "port",
        "requirepeer",
        "sslcert",
        "sslcompression",
        "sslcrl",
        "sslcrldir",
        "sslkey",
        "sslmode",
        "sslpassword",
        "sslrootcert",
        "target_session_attrs",
        "user",
    }
)


def _sanitize_dsn(url: str) -> str:
    """Return a libpq-compatible connection string.

    Keeps only the query parameters libpq understands so that connection strings
    rewritten by other tooling (the LiteLLM proxy adds pooling hints) stay usable.
    """
    base, separator, query = url.partition("?")
    if not separator:
        return url

    kept = [
        (key, value)
        for key, value in parse_qsl(query, keep_blank_values=True)
        if key.lower() in _LIBPQ_URI_PARAMS
    ]
    return f"{base}?{urlencode(kept)}" if kept else base


class Settings(BaseSettings):
    """Configuration settings loaded from environment variables or defaults.

    Attributes:
        database_url (SecretStr | None): Explicit PostgreSQL connection string.
        postgres_host (str): Hostname used when no explicit URL is provided.
        postgres_port (int): Port used when no explicit URL is provided.
        postgres_db (str | None): PostgreSQL database name.
        postgres_user (str | None): PostgreSQL user name.
        postgres_password (SecretStr | None): PostgreSQL password.
        research_schema (str): Database schema name for research metrics.
        valid_research_stages (list[str]): Permitted refactoring stages tracked by the hub.
        default_project (str): Project label used when passive traffic has no explicit project.
        default_stage (str): Stage label used when passive traffic has no explicit stage.
        ai_commit_prefix (str): Passive Git commit-message prefix used to identify agent commits.
        participating_projects (list[str]): Optional telemetry filter; empty means capture all.
        sync_batch_size (int): Maximum spend-log rows processed per synchronization batch.
        sync_overlap_minutes (int): Watermark overlap used to make incremental sync safe.
        session_window_minutes (int): Idle window used to group requests into sessions.

    """

    database_url: SecretStr | None = None
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str | None = None
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None

    research_schema: str = "ai_research"
    valid_research_stages: list[str] = [
        "admin",
        "baseline",
        "docs",
        "readability",
        "testing",
        "ontology",
    ]
    default_stage: str = "baseline"
    ai_commit_prefix: str = "AI:"
    participating_projects: list[str] = []
    sync_batch_size: int = 500
    sync_overlap_minutes: int = 5
    # Idle gap (minutes) used to group requests into work sessions when the caller
    # sends no explicit session_id. Requests from the same actor/project/stage inside
    # one fixed window roll up into a single research_sessions row.
    session_window_minutes: int = 30

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    def resolved_database_url(self) -> str:
        """Return a host-side PostgreSQL connection string.

        Uses an explicit `DATABASE_URL` when available and otherwise builds a URL from the
        PostgreSQL credentials used by the local Docker Compose stack. Either way the result
        is reduced to parameters libpq accepts, because the LiteLLM proxy appends its own
        pooling hints to `DATABASE_URL` inside the gateway container.
        """
        if self.database_url is not None:
            return _sanitize_dsn(self.database_url.get_secret_value())

        user = quote(self.postgres_user or "postgres", safe="")
        password_value = (
            self.postgres_password.get_secret_value() if self.postgres_password else "postgres"
        )
        password = quote(password_value, safe="")
        database = quote(self.postgres_db or "postgres", safe="")
        return (
            f"postgresql://{user}:{password}@{self.postgres_host}:{self.postgres_port}/{database}"
        )


settings = Settings()

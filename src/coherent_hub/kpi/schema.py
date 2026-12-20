"""Idempotent database schema initialization and migration for Coherent Hub."""

from datetime import datetime, timezone
from importlib import resources

import psycopg

from coherent_hub.config import settings

_SCHEMA_RESOURCE = "schema.sql"
_LEGACY_SCHEMA = "ai_research_legacy"

_MANAGED_TABLES: tuple[str, ...] = ("request_events", "research_sessions", "repo_commits")

_REQUIRED_COLUMNS: dict[str, set[str]] = {
    "request_events": {
        "request_id",
        "source",
        "session_id",
        "project",
        "refactoring_stage",
        "provider",
        "model",
        "total_tokens",
        "cache_read_tokens",
        "cache_write_tokens",
        "cost_usd",
        "latency_ms",
        "tool_calls_count",
        "created_at",
    },
    "research_sessions": {
        "session_id",
        "project",
        "refactoring_stage",
        "first_seen",
        "last_seen",
        "total_requests",
        "total_tokens",
        "total_cost_usd",
    },
    "repo_commits": {
        "project",
        "stage",
        "branch",
        "commit_hash",
        "is_agent",
        "lines_added",
        "lines_deleted",
    },
}

_ADDITIVE_MIGRATIONS: tuple[str, ...] = (
    "ALTER TABLE ai_research.request_events ADD COLUMN IF NOT EXISTS request_id TEXT",
    "ALTER TABLE ai_research.request_events "
    "ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'gateway_sync'",
    "CREATE UNIQUE INDEX IF NOT EXISTS request_events_request_id_key "
    "ON ai_research.request_events (request_id)",
)


def schema_sql() -> str:
    """Return the packaged SQL schema definition.

    Returns:
        str: Raw SQL text used to create or refresh the research schema.

    """
    return (
        resources.files("coherent_hub.kpi").joinpath(_SCHEMA_RESOURCE).read_text(encoding="utf-8")
    )


def _existing_columns(cur: psycopg.Cursor, table_name: str) -> set[str]:
    """Return existing column names for a table in the configured research schema."""
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s;
        """,
        (settings.research_schema, table_name),
    )
    return {row[0] for row in cur.fetchall()}


def _row_count(cur: psycopg.Cursor, table_name: str) -> int:
    """Return the number of stored rows for a known research table."""
    cur.execute(f"SELECT COUNT(*) FROM ai_research.{table_name}")  # noqa: S608
    row = cur.fetchone()
    return int(row[0]) if row else 0


def _archive_legacy_table(cur: psycopg.Cursor, table_name: str) -> None:
    """Move an incompatible empty legacy table into the archived legacy schema."""
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    archived_name = f"{table_name}_legacy_{suffix}"
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {_LEGACY_SCHEMA}")
    cur.execute(f"ALTER TABLE ai_research.{table_name} RENAME TO {archived_name}")
    cur.execute(f"ALTER TABLE ai_research.{archived_name} SET SCHEMA {_LEGACY_SCHEMA}")


def _prepare_current_schema(conn: psycopg.Connection) -> None:
    """Archive empty incompatible legacy tables before applying the current schema."""
    with conn.cursor() as cur:
        for table_name in _MANAGED_TABLES:
            existing_columns = _existing_columns(cur, table_name)
            if not existing_columns or _REQUIRED_COLUMNS[table_name].issubset(existing_columns):
                continue

            count = _row_count(cur, table_name)
            if count:
                raise RuntimeError(
                    f"ai_research.{table_name} uses an incompatible legacy schema and contains "
                    f"{count} rows. Export or archive those rows manually before initializing "
                    "the current Coherent Hub schema."
                )
            _archive_legacy_table(cur, table_name)


def ensure_schema(database_url: str | None = None) -> None:
    """Create or update the Coherent Hub research schema idempotently.

    Args:
        database_url (str | None): Optional connection string overriding configured settings.

    """
    url = database_url or settings.resolved_database_url()
    sql = schema_sql()

    with psycopg.connect(url) as conn:
        with conn.transaction():
            _prepare_current_schema(conn)
            with conn.cursor() as cur:
                cur.execute(sql)
                for migration in _ADDITIVE_MIGRATIONS:
                    cur.execute(migration)

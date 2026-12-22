"""Idempotent database schema initialization and migration for Coherent Hub."""

import re
from datetime import datetime, timezone
from importlib import resources

import psycopg

from coherent_hub.config import settings

_SCHEMA_RESOURCE = "schema.sql"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_MANAGED_TABLES: tuple[str, ...] = ("request_events", "research_sessions", "repo_commits")

_REQUIRED_COLUMNS: dict[str, set[str]] = {
    "request_events": {
        "request_id",
        "source",
        "branch_id",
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
        "branch_id",
        "project",
        "refactoring_stage",
        "total_requests",
        "total_tokens",
        "total_cost_usd",
    },
    "repo_commits": {
        "project",
        "branch_id",
        "commit_hash",
        "is_agent",
        "lines_added",
        "lines_deleted",
    },
}


def schema_name() -> str:
    """Return the validated research schema identifier from configuration."""
    name = settings.research_schema.strip()
    if not _IDENTIFIER_RE.fullmatch(name):
        raise ValueError(
            f"RESEARCH_SCHEMA must be a valid PostgreSQL identifier, got {settings.research_schema!r}."
        )
    return name


def _legacy_schema_name(schema: str) -> str:
    """Return the archive schema name paired with the active research schema."""
    return f"{schema}_legacy"


def _pre_schema_migrations(schema: str) -> tuple[str, ...]:
    """Return column/index renames that must run before the schema SQL."""
    return (
        f"""DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'request_events'
          AND column_name = 'session_id'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'request_events'
          AND column_name = 'branch_id'
    ) THEN
        ALTER TABLE {schema}.request_events RENAME COLUMN session_id TO branch_id;
    END IF;
END $$;""",  # noqa: S608
        f"""DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'research_sessions'
          AND column_name = 'session_id'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'research_sessions'
          AND column_name = 'branch_id'
    ) THEN
        ALTER TABLE {schema}.research_sessions RENAME COLUMN session_id TO branch_id;
    END IF;
END $$;""",  # noqa: S608
        f"""DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'repo_commits'
          AND column_name = 'branch'
    ) AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = '{schema}'
          AND table_name = 'repo_commits'
          AND column_name = 'branch_id'
    ) THEN
        ALTER TABLE {schema}.repo_commits RENAME COLUMN branch TO branch_id;
    END IF;
END $$;""",  # noqa: S608
        f"DROP INDEX IF EXISTS {schema}.request_events_session_idx",
        f"DROP INDEX IF EXISTS {schema}.research_sessions_project_session_key",
    )


def _primary_key_migration(
    schema: str,
    table: str,
    columns: tuple[str, ...],
    legacy_index: str,
) -> str:
    """Return SQL that replaces a legacy primary key with the composite contract key."""
    desired_columns = "ARRAY[" + ", ".join(f"'{column}'" for column in columns) + "]"
    column_list = ", ".join(columns)
    return f"""DO $$
DECLARE
    pk_name text;
    pk_cols text[];
BEGIN
    SELECT c.conname, array_agg(a.attname ORDER BY k.ord)
    INTO pk_name, pk_cols
    FROM pg_constraint c
    JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
    JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
    WHERE c.conrelid = '{schema}.{table}'::regclass
      AND c.contype = 'p'
    GROUP BY c.conname;

    EXECUTE 'DROP INDEX IF EXISTS {schema}.{legacy_index}';
    IF pk_cols = {desired_columns} THEN
        RETURN;
    END IF;
    IF pk_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE {schema}.{table} DROP CONSTRAINT %I', pk_name);
    END IF;
    EXECUTE 'ALTER TABLE {schema}.{table} ADD PRIMARY KEY ({column_list})';
END $$;"""  # noqa: S608


def _additive_migrations(schema: str) -> tuple[str, ...]:
    """Return idempotent additive migrations for the configured research schema."""
    return (
        f"ALTER TABLE {schema}.request_events ADD COLUMN IF NOT EXISTS request_id TEXT",
        f"ALTER TABLE {schema}.request_events "
        "ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'direct_callback'",
        f"ALTER TABLE {schema}.request_events ALTER COLUMN source SET DEFAULT 'direct_callback'",
        f"ALTER TABLE {schema}.request_events ADD COLUMN IF NOT EXISTS model_version VARCHAR(100)",
        f"ALTER TABLE {schema}.request_events ADD COLUMN IF NOT EXISTS finish_reason VARCHAR(50)",
        f"ALTER TABLE {schema}.request_events "
        "ADD COLUMN IF NOT EXISTS prompt_tokens INTEGER DEFAULT 0",
        f"ALTER TABLE {schema}.request_events "
        "ADD COLUMN IF NOT EXISTS completion_tokens INTEGER DEFAULT 0",
        f"ALTER TABLE {schema}.request_events ADD COLUMN IF NOT EXISTS ttft_ms INTEGER",
        f"ALTER TABLE {schema}.request_events ALTER COLUMN request_id SET NOT NULL",
        f"CREATE UNIQUE INDEX IF NOT EXISTS request_events_request_id_key "
        f"ON {schema}.request_events (request_id)",
        f"ALTER TABLE {schema}.request_events ALTER COLUMN refactoring_stage DROP DEFAULT",
        f"ALTER TABLE {schema}.repo_commits ADD COLUMN IF NOT EXISTS committed_at TIMESTAMPTZ",
        f"ALTER TABLE {schema}.repo_commits DROP COLUMN IF EXISTS stage",
        f"ALTER TABLE {schema}.research_sessions DROP COLUMN IF EXISTS first_seen",
        f"ALTER TABLE {schema}.research_sessions DROP COLUMN IF EXISTS last_seen",
        f"ALTER TABLE {schema}.research_sessions ALTER COLUMN total_cost_usd TYPE NUMERIC(10, 6) USING total_cost_usd::NUMERIC(10, 6)",
        f"ALTER TABLE {schema}.research_sessions ALTER COLUMN total_cost_usd SET DEFAULT 0.0",
        f"ALTER TABLE {schema}.research_sessions ALTER COLUMN project SET NOT NULL",
        f"ALTER TABLE {schema}.repo_commits DROP COLUMN IF EXISTS recorded_at",
        _primary_key_migration(
            schema,
            "research_sessions",
            ("project", "branch_id"),
            "research_sessions_project_branch_key",
        ),
        _primary_key_migration(
            schema,
            "repo_commits",
            ("project", "branch_id", "commit_hash"),
            "repo_commits_project_branch_commit_key",
        ),
    )


def schema_sql() -> str:
    """Return the packaged SQL schema definition for the configured schema.

    Returns:
        str: Raw SQL text used to create or refresh the research schema.

    """
    schema = schema_name()
    sql = resources.files("coherent_hub.kpi").joinpath(_SCHEMA_RESOURCE).read_text(encoding="utf-8")
    return sql.replace("ai_research", schema)


def _existing_columns(cur: psycopg.Cursor, table_name: str, schema: str) -> set[str]:
    """Return existing column names for a table in the configured research schema."""
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = %s AND table_name = %s;
        """,
        (schema, table_name),
    )
    return {row[0] for row in cur.fetchall()}


def _row_count(cur: psycopg.Cursor, table_name: str, schema: str) -> int:
    """Return the number of stored rows for a known research table."""
    cur.execute(f"SELECT COUNT(*) FROM {schema}.{table_name}")  # noqa: S608
    row = cur.fetchone()
    return int(row[0]) if row else 0


def _archive_legacy_table(cur: psycopg.Cursor, table_name: str, schema: str) -> None:
    """Move an incompatible empty legacy table into the archived legacy schema."""
    legacy_schema = _legacy_schema_name(schema)
    suffix = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")
    archived_name = f"{table_name}_legacy_{suffix}"
    cur.execute(f"CREATE SCHEMA IF NOT EXISTS {legacy_schema}")
    cur.execute(f"ALTER TABLE {schema}.{table_name} RENAME TO {archived_name}")
    cur.execute(f"ALTER TABLE {schema}.{archived_name} SET SCHEMA {legacy_schema}")


def _prepare_current_schema(conn: psycopg.Connection, schema: str) -> None:
    """Archive empty incompatible legacy tables before applying the current schema."""
    with conn.cursor() as cur:
        for table_name in _MANAGED_TABLES:
            existing_columns = _existing_columns(cur, table_name, schema)
            if not existing_columns or _REQUIRED_COLUMNS[table_name].issubset(existing_columns):
                continue

            count = _row_count(cur, table_name, schema)
            if count:
                raise RuntimeError(
                    f"{schema}.{table_name} uses an incompatible legacy schema and contains "
                    f"{count} rows. Export or archive those rows manually before initializing "
                    "the current Coherent Hub schema."
                )
            _archive_legacy_table(cur, table_name, schema)


def ensure_schema(database_url: str | None = None) -> None:
    """Create or update the Coherent Hub research schema idempotently.

    Args:
        database_url (str | None): Optional connection string overriding configured settings.

    """
    url = database_url or settings.resolved_database_url()
    schema = schema_name()
    sql = schema_sql()

    with psycopg.connect(url) as conn:
        with conn.transaction():
            with conn.cursor() as cur:
                for migration in _pre_schema_migrations(schema):
                    cur.execute(migration)
            _prepare_current_schema(conn, schema)
            with conn.cursor() as cur:
                cur.execute(sql)
                for migration in _additive_migrations(schema):
                    cur.execute(migration)

"""Schema bootstrap idempotency and contract checks."""

import psycopg

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema, schema_name

_REQUIRED_TABLES = {"request_events", "research_sessions", "repo_commits", "sync_state"}


def _column_fingerprint(cur: psycopg.Cursor, schema: str) -> dict[str, list[str]]:
    """Return the research schema shape as a stable comparable mapping."""
    cur.execute(
        """
        SELECT table_name, column_name, data_type, is_nullable
        FROM information_schema.columns
        WHERE table_schema = %s
        ORDER BY table_name, column_name;
        """,
        (schema,),
    )
    fingerprint: dict[str, list[str]] = {}
    for table_name, column_name, data_type, is_nullable in cur.fetchall():
        fingerprint.setdefault(table_name, []).append(f"{column_name}:{data_type}:{is_nullable}")
    return fingerprint


def _primary_keys(cur: psycopg.Cursor, schema: str) -> dict[str, list[str]]:
    """Return each table's primary key columns in key order."""
    cur.execute(
        """
        SELECT cl.relname, array_agg(a.attname ORDER BY k.ord)
        FROM pg_constraint c
        JOIN pg_class cl ON cl.oid = c.conrelid
        JOIN unnest(c.conkey) WITH ORDINALITY AS k(attnum, ord) ON true
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.attnum
        WHERE c.contype = 'p'
          AND cl.relnamespace = %s::regnamespace
        GROUP BY cl.relname;
        """,
        (schema,),
    )
    return {table_name: list(columns) for table_name, columns in cur.fetchall()}


def test_schema_bootstrap_is_idempotent():
    """Repeated bootstrap must leave the research schema unchanged."""
    db_url = settings.resolved_database_url()
    schema = schema_name()

    ensure_schema(db_url)
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        before = _column_fingerprint(cur, schema)

    ensure_schema(db_url)
    ensure_schema(db_url)

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        after = _column_fingerprint(cur, schema)
        primary_keys = _primary_keys(cur, schema)
        cur.execute(
            """
            SELECT indexname
            FROM pg_indexes
            WHERE schemaname = %s AND tablename = 'request_events';
            """,
            (schema,),
        )
        indexes = {row[0] for row in cur.fetchall()}
        cur.execute(
            """
            SELECT table_name, column_default
            FROM information_schema.columns
            WHERE table_schema = %s AND column_name = 'refactoring_stage'
            ORDER BY table_name;
            """,
            (schema,),
        )
        stage_defaults = dict(cur.fetchall())

    assert _REQUIRED_TABLES <= set(after), f"Missing tables: {_REQUIRED_TABLES - set(after)}"
    assert before == after, "Re-running the schema bootstrap changed the schema shape."
    assert "request_events_request_id_key" in indexes, "request_id uniqueness index is missing."
    assert any(column.startswith("source:") for column in after["request_events"]), (
        "request_events.source tag column is missing."
    )
    assert primary_keys == {
        "request_events": ["event_id"],
        "research_sessions": ["project", "branch_id"],
        "repo_commits": ["project", "branch_id", "commit_hash"],
        "sync_state": ["key"],
    }, f"Unexpected primary keys: {primary_keys}"
    assert "project:text:NO" in after["research_sessions"], (
        "research_sessions.project must be NOT NULL."
    )
    assert "refactoring_stage:character varying:NO" in after["request_events"]
    assert "refactoring_stage:text:NO" in after["research_sessions"]
    assert stage_defaults == {"request_events": None, "research_sessions": None}, (
        f"Legacy refactoring_stage defaults remain: {stage_defaults}"
    )

"""Schema bootstrap idempotency and contract checks."""

import psycopg

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema

_REQUIRED_TABLES = {"request_events", "research_sessions", "repo_commits", "sync_state"}


def _column_fingerprint(cur: psycopg.Cursor) -> dict[str, list[str]]:
    """Return the research schema shape as a stable comparable mapping."""
    cur.execute(
        """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'ai_research'
        ORDER BY table_name, column_name;
        """
    )
    fingerprint: dict[str, list[str]] = {}
    for table_name, column_name, data_type in cur.fetchall():
        fingerprint.setdefault(table_name, []).append(f"{column_name}:{data_type}")
    return fingerprint


def test_schema_bootstrap_is_idempotent():
    """Repeated bootstrap must leave the research schema unchanged."""
    db_url = settings.resolved_database_url()

    ensure_schema(db_url)
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        before = _column_fingerprint(cur)

    ensure_schema(db_url)
    ensure_schema(db_url)

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        after = _column_fingerprint(cur)
        cur.execute(
            """
            SELECT indexname
            FROM pg_indexes
            WHERE schemaname = 'ai_research' AND tablename = 'request_events';
            """
        )
        indexes = {row[0] for row in cur.fetchall()}

    assert _REQUIRED_TABLES <= set(after), f"Missing tables: {_REQUIRED_TABLES - set(after)}"
    assert before == after, "Re-running the schema bootstrap changed the schema shape."
    assert "request_events_request_id_key" in indexes, "request_id uniqueness index is missing."
    assert any(column.startswith("source:") for column in after["request_events"]), (
        "request_events.source tag column is missing."
    )

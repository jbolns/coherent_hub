"""Gateway spend-log synchronization checks against the local Postgres database."""

import psycopg
from dotenv import load_dotenv

from coherent_hub.config import settings
from coherent_hub.kpi.schema import schema_name
from coherent_hub.kpi.sync import sync_spend_logs

# Force load .env file from working directory
load_dotenv(override=True)

SCHEMA = schema_name()


def test_gateway_sync_is_idempotent():
    """Consecutive syncs must not duplicate events and must persist the watermark."""
    db_url = settings.resolved_database_url()

    sync_spend_logs(batch_size=50)
    sync_spend_logs(batch_size=50)

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT COUNT(*), COUNT(DISTINCT request_id)
            FROM {SCHEMA}.request_events
            WHERE source = 'gateway_sync';
            """  # noqa: S608
        )
        total, distinct = cur.fetchone()
        assert total == distinct, "Gateway sync duplicated request events."

        cur.execute(
            f"SELECT value FROM {SCHEMA}.sync_state WHERE key = 'litellm_spend_logs';"  # noqa: S608
        )
        watermark = cur.fetchone()
        assert watermark is not None, "Gateway sync did not persist its watermark."
        assert watermark[0].get("last_start_time"), "Watermark is missing last_start_time."

        # Every synced event must roll up into a research session
        cur.execute(
            f"""
            SELECT COUNT(*)
            FROM {SCHEMA}.request_events e
            WHERE e.source = 'gateway_sync'
              AND NOT EXISTS (
                  SELECT 1 FROM {SCHEMA}.research_sessions s
                  WHERE s.project = e.project
                    AND s.branch_id = e.branch_id
              );
            """  # noqa: S608
        )
        orphaned = cur.fetchone()[0]
        assert orphaned == 0, f"{orphaned} gateway events have no research session rollup."

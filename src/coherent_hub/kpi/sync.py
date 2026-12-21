"""Passive synchronization from LiteLLM spend logs into curated research tables.

The gateway persists one row per request in `public."LiteLLM_SpendLogs"`. This module
incrementally copies successful rows into `ai_research.request_events` using an idempotent
watermark, then recomputes `ai_research.research_sessions` rollups from those events.

Field mapping notes:
- `model` holds the gateway-facing model alias (`model_group`), matching the value clients
  pass to the proxy. `model_version` holds the concrete model string actually dispatched.
- Cache token counts are read from `metadata.usage_object`; the gateway does not store
  response bodies, so `finish_reason` stays null and `tool_calls_count` stays zero.
- Strict-Header Contract: Spend log entries MUST carry an explicit project, stage, and branch id
  (`branch_id` / `x-branch-id` — the only session identity; there is no fallback).
  Entries missing any of these requirements or referencing projects outside `PARTICIPATING_PROJECTS`
  or stages outside `VALID_RESEARCH_STAGES` are strictly excluded.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import psycopg

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema

_SYNC_KEY = "litellm_spend_logs"
_MAX_BATCHES = 1000

_WATERMARK_SQL = """
SELECT value->>'last_start_time'
FROM ai_research.sync_state
WHERE key = %s;
"""

_SELECT_SQL = """
WITH raw_extract AS (
    SELECT
        request_id,
        COALESCE(
            NULLIF(metadata->'spend_logs_metadata'->>'branch_id', ''),
            NULLIF(metadata->'requester_custom_headers'->>'x-branch-id', ''),
            NULLIF(metadata->'headers'->>'x-branch-id', '')
        ) AS session_id,
        COALESCE(
            NULLIF(metadata->'spend_logs_metadata'->>'project', ''),
            NULLIF(metadata->'requester_custom_headers'->>'x-project', ''),
            NULLIF(metadata->'headers'->>'x-project', ''),
            NULLIF(metadata->>'user_api_key_project_alias', '')
        ) AS project,
        COALESCE(
            NULLIF(metadata->'spend_logs_metadata'->>'refactoring_stage', ''),
            NULLIF(metadata->'spend_logs_metadata'->>'stage', ''),
            NULLIF(metadata->'requester_custom_headers'->>'x-research-stage', ''),
            NULLIF(metadata->'headers'->>'x-research-stage', '')
        ) AS refactoring_stage,
        LEFT(COALESCE(
            NULLIF(custom_llm_provider, ''),
            NULLIF(split_part(COALESCE(model, ''), '/', 1), ''),
            'unknown'
        ), 50) AS provider,
        LEFT(COALESCE(NULLIF(model_group, ''), NULLIF(model, ''), 'unknown'), 100) AS model,
        LEFT(COALESCE(NULLIF(model, ''), NULLIF(model_group, ''), 'unknown'), 100) AS model_version,
        CASE
            WHEN jsonb_typeof(response) = 'object'
            THEN LEFT(response->'choices'->0->>'finish_reason', 50)
        END AS finish_reason,
        COALESCE(prompt_tokens, 0) AS prompt_tokens,
        COALESCE(completion_tokens, 0) AS completion_tokens,
        COALESCE(NULLIF(total_tokens, 0), COALESCE(prompt_tokens, 0) + COALESCE(completion_tokens, 0)) AS total_tokens,
        COALESCE(
            CASE
                WHEN jsonb_typeof(metadata->'usage_object') = 'object'
                THEN NULLIF(metadata->'usage_object'->>'cache_read_input_tokens', '')::integer
            END,
            0
        ) AS cache_read_tokens,
        COALESCE(
            CASE
                WHEN jsonb_typeof(metadata->'usage_object') = 'object'
                THEN NULLIF(metadata->'usage_object'->>'cache_creation_input_tokens', '')::integer
            END,
            0
        ) AS cache_write_tokens,
        COALESCE(spend, 0) AS cost_usd,
        COALESCE(
            request_duration_ms,
            ((EXTRACT(EPOCH FROM ("endTime" - "startTime")) * 1000)::integer)
        ) AS latency_ms,
        CASE
            WHEN "completionStartTime" IS NOT NULL AND "startTime" IS NOT NULL
            THEN ((EXTRACT(EPOCH FROM ("completionStartTime" - "startTime")) * 1000)::integer)
        END AS ttft_ms,
        CASE
            WHEN jsonb_typeof(response) = 'object'
                 AND jsonb_typeof(response->'choices'->0->'message'->'tool_calls') = 'array'
            THEN jsonb_array_length(response->'choices'->0->'message'->'tool_calls')
            ELSE 0
        END AS tool_calls_count,
        ("startTime" AT TIME ZONE 'UTC') AS created_at
    FROM public."LiteLLM_SpendLogs"
    WHERE status = 'success'
      AND request_id IS NOT NULL
      AND "startTime" IS NOT NULL
      AND (
          %(watermark)s::timestamptz IS NULL
          OR "startTime" > (
              (%(watermark)s::timestamptz AT TIME ZONE 'UTC') - make_interval(mins => %(overlap)s)
          )
      )
)
SELECT
    request_id,
    LEFT(session_id, 255),
    LEFT(project, 255),
    LEFT(refactoring_stage, 100),
    provider,
    model,
    model_version,
    finish_reason,
    prompt_tokens,
    completion_tokens,
    total_tokens,
    cache_read_tokens,
    cache_write_tokens,
    cost_usd,
    latency_ms,
    ttft_ms,
    tool_calls_count,
    created_at
FROM raw_extract
-- Barrier 1 & Barrier 2 Check: Explicit Session, Whitelisted Project, and Valid Stage required
WHERE session_id IS NOT NULL
  AND project = ANY(%(participating_projects)s)
  AND refactoring_stage = ANY(%(valid_stages)s)
ORDER BY created_at ASC, request_id ASC
LIMIT %(batch)s;
"""

_INSERT_SQL = """
INSERT INTO ai_research.request_events (
    request_id, source, session_id, project, refactoring_stage, provider, model, model_version,
    finish_reason, prompt_tokens, completion_tokens, total_tokens, cache_read_tokens,
    cache_write_tokens, cost_usd, latency_ms, ttft_ms, tool_calls_count, created_at
)
VALUES (
    %s, 'gateway_sync', %s, %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s, %s, %s, %s
)
ON CONFLICT (request_id) DO NOTHING
RETURNING session_id;
"""

_SESSION_SQL = """
WITH aggregate AS (
    SELECT
        session_id,
        MIN(created_at) AS first_seen,
        MAX(created_at) AS last_seen,
        COUNT(*) AS total_requests,
        COALESCE(SUM(total_tokens), 0) AS total_tokens,
        COALESCE(SUM(cost_usd), 0) AS total_cost_usd
    FROM ai_research.request_events
    WHERE session_id = ANY(%s)
    GROUP BY session_id
), latest AS (
    SELECT DISTINCT ON (session_id)
        session_id,
        project,
        refactoring_stage
    FROM ai_research.request_events
    WHERE session_id = ANY(%s)
    ORDER BY session_id, created_at DESC
)
INSERT INTO ai_research.research_sessions (
    session_id, project, refactoring_stage, first_seen, last_seen,
    total_requests, total_tokens, total_cost_usd
)
SELECT
    latest.session_id,
    latest.project,
    latest.refactoring_stage,
    aggregate.first_seen,
    aggregate.last_seen,
    aggregate.total_requests,
    aggregate.total_tokens,
    aggregate.total_cost_usd
FROM latest
JOIN aggregate USING (session_id)
ON CONFLICT (session_id) DO UPDATE SET
    project = EXCLUDED.project,
    refactoring_stage = EXCLUDED.refactoring_stage,
    first_seen = LEAST(ai_research.research_sessions.first_seen, EXCLUDED.first_seen),
    last_seen = GREATEST(ai_research.research_sessions.last_seen, EXCLUDED.last_seen),
    total_requests = EXCLUDED.total_requests,
    total_tokens = EXCLUDED.total_tokens,
    total_cost_usd = EXCLUDED.total_cost_usd;
"""

_STATE_SQL = """
INSERT INTO ai_research.sync_state (key, value)
VALUES (%s, %s::jsonb)
ON CONFLICT (key) DO UPDATE SET value = ai_research.sync_state.value || EXCLUDED.value;
"""


def _ensure_utc(dt: datetime) -> datetime:
    """Ensure a datetime instance is timezone-aware and set to UTC."""
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _parse_watermark(value: str | None) -> datetime | None:
    """Return the stored watermark as a timezone-aware UTC datetime."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _read_watermark(conn: psycopg.Connection) -> str | None:
    """Return the stored spend-log synchronization watermark."""
    with conn.cursor() as cur:
        cur.execute(_WATERMARK_SQL, (_SYNC_KEY,))
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _fetch_batch(conn: psycopg.Connection, watermark: str | None, batch_size: int) -> list[tuple]:
    """Fetch one mapped batch of successful gateway spend-log rows complying with strict headers."""
    with conn.cursor() as cur:
        cur.execute(
            _SELECT_SQL,
            {
                "participating_projects": list(settings.participating_projects),
                "valid_stages": list(settings.valid_research_stages),
                "watermark": watermark,
                "overlap": settings.sync_overlap_minutes,
                "batch": batch_size,
            },
        )
        return cur.fetchall()


def _insert_events(
    conn: psycopg.Connection,
    rows: list[tuple],
) -> tuple[int, set[str], datetime | None]:
    """Insert request events idempotently and return newly touched session identifiers."""
    inserted = 0
    session_ids: set[str] = set()
    max_start: datetime | None = None

    with conn.cursor() as cur:
        for row in rows:
            created_at = row[-1]
            if isinstance(created_at, datetime):
                created_at_utc = _ensure_utc(created_at)
                if max_start is None or created_at_utc > max_start:
                    max_start = created_at_utc

            cur.execute(_INSERT_SQL, row)
            result = cur.fetchone()
            if result:
                inserted += 1
                session_ids.add(result[0])

    return inserted, session_ids, max_start


def _refresh_sessions(conn: psycopg.Connection, session_ids: set[str]) -> None:
    """Recompute session rollups from persisted request events."""
    if not session_ids:
        return

    identifiers = list(session_ids)
    with conn.cursor() as cur:
        cur.execute(_SESSION_SQL, (identifiers, identifiers))


def _write_state(
    conn: psycopg.Connection,
    watermark: str | datetime | None,
    rows_processed: int,
) -> None:
    """Store synchronization progress for the next incremental run."""
    value: dict[str, Any] = {
        "last_synced_at": datetime.now(timezone.utc).isoformat(),
        "last_batch_rows": rows_processed,
    }
    if watermark is not None:
        value["last_start_time"] = (
            watermark.isoformat() if isinstance(watermark, datetime) else str(watermark)
        )

    with conn.cursor() as cur:
        cur.execute(_STATE_SQL, (_SYNC_KEY, json.dumps(value)))


def sync_spend_logs(database_url: str | None = None, batch_size: int | None = None) -> int:
    """Synchronize successful LiteLLM spend-log records into the research schema.

    Args:
        database_url (str | None): Optional connection string overriding configured settings.
        batch_size (int | None): Optional maximum spend-log rows processed per batch.

    Returns:
        int: Number of newly inserted request events.

    """
    url = database_url or settings.resolved_database_url()
    limit = batch_size or settings.sync_batch_size
    ensure_schema(url)

    inserted = 0
    with psycopg.connect(url) as conn:
        for _ in range(_MAX_BATCHES):
            with conn.transaction():
                watermark = _read_watermark(conn)
                rows = _fetch_batch(conn, watermark, limit)
                if not rows:
                    _write_state(conn, watermark, 0)
                    return inserted

                previous = _parse_watermark(watermark)
                batch_inserted, session_ids, max_start = _insert_events(conn, rows)
                _refresh_sessions(conn, session_ids)

                new_watermark = max_start or (previous if previous else watermark)
                _write_state(conn, new_watermark, len(rows))
                inserted += batch_inserted

            if len(rows) < limit:
                return inserted
            if max_start is not None and previous is not None and max_start <= previous:
                # Prevent infinite loops if watermark progress stalls
                return inserted

    return inserted

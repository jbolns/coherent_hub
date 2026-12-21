"""Passive synchronization from LiteLLM spend logs into curated research tables.

The gateway persists one row per request in `public."LiteLLM_SpendLogs"`. This module
incrementally copies successful rows into the configured research schema's
`request_events` using an idempotent keyset cursor, then recomputes
`research_sessions` rollups from those events.

Field mapping notes:
- `model` holds the gateway-facing model alias (`model_group`), matching the value clients
  pass to the proxy. `model_version` holds the concrete model string actually dispatched.
- Cache token counts are read from `metadata.usage_object`; both provider-native and
  OpenAI-style cache token fields are supported.
- Strict-Header Contract: Spend log entries MUST carry an explicit project, stage, and branch id
  (`branch_id` / `x-branch-id` — the only session identity; there is no fallback).
  Entries missing any of these requirements or referencing projects outside `PARTICIPATING_PROJECTS`
  or stages outside `VALID_RESEARCH_STAGES` are strictly excluded.
- LiteLLM spend logs only persist headers supplied via `spend_logs_metadata`; ordinary
  `X-*` headers are captured by the direct callback, not by offline spend-log sync.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import psycopg

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema, schema_name

_SYNC_KEY = "litellm_spend_logs"
_MAX_BATCHES = 1000

_WATERMARK_SQL = """
SELECT value->>'last_start_time'
FROM {schema}.sync_state
WHERE key = %s;
"""

_SELECT_SQL = """
WITH raw_extract AS (
    SELECT
        request_id,
        COALESCE(
            NULLIF(btrim(metadata->'spend_logs_metadata'->>'branch_id'), ''),
            NULLIF(btrim(metadata->'requester_custom_headers'->>'x-branch-id'), ''),
            NULLIF(btrim(metadata->'headers'->>'x-branch-id'), '')
        ) AS session_id,
        COALESCE(
            NULLIF(btrim(metadata->'spend_logs_metadata'->>'project'), ''),
            NULLIF(btrim(metadata->'requester_custom_headers'->>'x-project'), ''),
            NULLIF(btrim(metadata->'headers'->>'x-project'), ''),
            NULLIF(btrim(metadata->>'user_api_key_project_alias'), '')
        ) AS project,
        LOWER(BTRIM(COALESCE(
            NULLIF(metadata->'spend_logs_metadata'->>'refactoring_stage', ''),
            NULLIF(metadata->'spend_logs_metadata'->>'stage', ''),
            NULLIF(metadata->'requester_custom_headers'->>'x-research-stage', ''),
            NULLIF(metadata->'headers'->>'x-research-stage', '')
        ))) AS refactoring_stage,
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
                THEN COALESCE(
                    NULLIF(metadata->'usage_object'->>'cache_read_input_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->>'cache_read_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->'prompt_tokens_details'->>'cached_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->'prompt_tokens_details'->>'cache_read_tokens', '')::integer
                )
            END,
            0
        ) AS cache_read_tokens,
        COALESCE(
            CASE
                WHEN jsonb_typeof(metadata->'usage_object') = 'object'
                THEN COALESCE(
                    NULLIF(metadata->'usage_object'->>'cache_creation_input_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->>'cache_write_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->'prompt_tokens_details'->>'cache_write_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->'prompt_tokens_details'->>'cache_creation_tokens', '')::integer,
                    NULLIF(metadata->'usage_object'->'prompt_tokens_details'->>'cache_creation_input_tokens', '')::integer
                )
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
          OR ("startTime" AT TIME ZONE 'UTC') >= (
              (%(watermark)s::timestamptz AT TIME ZONE 'UTC')
              - make_interval(mins => %(overlap)s)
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
  AND (
      %(cursor_ts)s::timestamptz IS NULL
      OR (created_at::timestamptz, request_id) > (
          %(cursor_ts)s::timestamptz,
          %(cursor_request_id)s::text
      )
  )
ORDER BY created_at ASC, request_id ASC
LIMIT %(batch)s;
"""

_INSERT_SQL = """
INSERT INTO {schema}.request_events (
    request_id, source, session_id, project, refactoring_stage, provider, model, model_version,
    finish_reason, prompt_tokens, completion_tokens, total_tokens, cache_read_tokens,
    cache_write_tokens, cost_usd, latency_ms, ttft_ms, tool_calls_count, created_at
)
VALUES (
    %s, 'gateway_sync', %s, %s, %s, %s, %s, %s, %s, %s,
    %s, %s, %s, %s, %s, %s, %s, %s, %s
)
ON CONFLICT (request_id) DO NOTHING
RETURNING project, session_id;
"""

_SESSION_SQL = """
WITH target AS (
    SELECT project, session_id
    FROM unnest(%s::text[], %s::text[]) AS t(project, session_id)
), aggregate AS (
    SELECT
        e.project,
        e.session_id,
        COUNT(*) AS total_requests,
        COALESCE(SUM(e.total_tokens), 0) AS total_tokens,
        COALESCE(SUM(e.cost_usd), 0) AS total_cost_usd
    FROM {schema}.request_events e
    JOIN target t USING (project, session_id)
    GROUP BY e.project, e.session_id
), latest AS (
    SELECT DISTINCT ON (e.project, e.session_id)
        e.project,
        e.session_id,
        e.refactoring_stage
    FROM {schema}.request_events e
    JOIN target t USING (project, session_id)
    ORDER BY e.project, e.session_id, e.created_at DESC
)
INSERT INTO {schema}.research_sessions (
    session_id, project, refactoring_stage,
    total_requests, total_tokens, total_cost_usd
)
SELECT
    latest.session_id,
    latest.project,
    latest.refactoring_stage,
    aggregate.total_requests,
    aggregate.total_tokens,
    aggregate.total_cost_usd
FROM latest
JOIN aggregate USING (project, session_id)
ON CONFLICT (project, session_id) DO UPDATE SET
    refactoring_stage = EXCLUDED.refactoring_stage,
    total_requests = EXCLUDED.total_requests,
    total_tokens = EXCLUDED.total_tokens,
    total_cost_usd = EXCLUDED.total_cost_usd;
"""

_STATE_SQL = """
INSERT INTO {schema}.sync_state (key, value)
VALUES (%s, %s::jsonb)
ON CONFLICT (key) DO UPDATE SET value = {schema}.sync_state.value || EXCLUDED.value;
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
    schema = schema_name()
    with conn.cursor() as cur:
        cur.execute(_WATERMARK_SQL.format(schema=schema), (_SYNC_KEY,))
        row = cur.fetchone()
    return row[0] if row and row[0] else None


def _fetch_batch(
    conn: psycopg.Connection,
    watermark: str | None,
    batch_size: int,
    cursor_ts: datetime | None = None,
    cursor_request_id: str | None = None,
) -> list[tuple]:
    """Fetch one keyset page of spend-log rows complying with the strict header contract."""
    schema = schema_name()
    with conn.cursor() as cur:
        cur.execute(
            _SELECT_SQL.format(schema=schema),
            {
                "participating_projects": list(settings.participating_projects),
                "valid_stages": list(settings.valid_research_stages),
                "watermark": watermark,
                "overlap": settings.sync_overlap_minutes,
                "batch": batch_size,
                "cursor_ts": cursor_ts,
                "cursor_request_id": cursor_request_id,
            },
        )
        return cur.fetchall()


def _insert_events(
    conn: psycopg.Connection,
    rows: list[tuple],
) -> tuple[int, set[tuple[str, str]], datetime | None]:
    """Insert request events idempotently and return newly touched session keys."""
    schema = schema_name()
    insert_sql = _INSERT_SQL.format(schema=schema)
    inserted = 0
    session_keys: set[tuple[str, str]] = set()
    max_start: datetime | None = None

    with conn.cursor() as cur:
        for row in rows:
            created_at = row[-1]
            if isinstance(created_at, datetime):
                created_at_utc = _ensure_utc(created_at)
                if max_start is None or created_at_utc > max_start:
                    max_start = created_at_utc

            cur.execute(insert_sql, row)
            result = cur.fetchone()
            if result:
                inserted += 1
                session_keys.add((result[0], result[1]))

    return inserted, session_keys, max_start


def _refresh_sessions(conn: psycopg.Connection, session_keys: set[tuple[str, str]]) -> None:
    """Recompute session rollups from persisted request events."""
    if not session_keys:
        return

    schema = schema_name()
    projects = [project for project, _ in session_keys]
    session_ids = [session_id for _, session_id in session_keys]
    with conn.cursor() as cur:
        cur.execute(_SESSION_SQL.format(schema=schema), (projects, session_ids))


def _write_state(
    conn: psycopg.Connection,
    watermark: str | datetime | None,
    rows_processed: int,
) -> None:
    """Store synchronization progress for the next incremental run."""
    schema = schema_name()
    value: dict[str, Any] = {
        "last_synced_at": datetime.now(timezone.utc).isoformat(),
        "last_batch_rows": rows_processed,
    }
    if watermark is not None:
        value["last_start_time"] = (
            watermark.isoformat() if isinstance(watermark, datetime) else str(watermark)
        )

    with conn.cursor() as cur:
        cur.execute(_STATE_SQL.format(schema=schema), (_SYNC_KEY, json.dumps(value)))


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
    cursor_ts: datetime | None = None
    cursor_request_id: str | None = None

    with psycopg.connect(url) as conn:
        high_watermark = _parse_watermark(_read_watermark(conn))
        for _ in range(_MAX_BATCHES):
            with conn.transaction():
                watermark = high_watermark.isoformat() if high_watermark else None
                rows = _fetch_batch(
                    conn,
                    watermark,
                    limit,
                    cursor_ts=cursor_ts,
                    cursor_request_id=cursor_request_id,
                )
                if not rows:
                    _write_state(conn, high_watermark, 0)
                    return inserted

                batch_inserted, session_keys, max_start = _insert_events(conn, rows)
                _refresh_sessions(conn, session_keys)

                if max_start is not None and (
                    high_watermark is None or max_start > high_watermark
                ):
                    high_watermark = max_start
                _write_state(conn, high_watermark, len(rows))
                inserted += batch_inserted

                last_row = rows[-1]
                last_created_at = last_row[-1]
                cursor_ts = (
                    _ensure_utc(last_created_at)
                    if isinstance(last_created_at, datetime)
                    else None
                )
                cursor_request_id = last_row[0]

            if len(rows) < limit:
                return inserted

    return inserted

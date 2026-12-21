"""LiteLLM telemetry ingestion handler for Coherent Hub.

Hooks into LiteLLM success events to passively capture API requests, token usage,
costs, timing, finish reasons, provider info, refactoring stage, and session metadata,
persisting them directly into `request_events` while auto-bootstrapping and updating
`research_sessions`.

The proxy registers the module-level `coherent_hub_logger` instance itself, via
`litellm_settings.callbacks: coherent_hub.telemetry.coherent_hub_logger`; importing this
module has no side effects. Host-side callers that want in-process capture (the CLI, the
tests) register explicitly with `register_logger()`.
"""

import asyncio
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

import litellm
import psycopg
from litellm.integrations.custom_logger import CustomLogger

from coherent_hub.config import settings
from coherent_hub.kpi.schema import ensure_schema, schema_name

_SCHEMA_READY = False


def _as_dict(value: Any) -> dict[str, Any]:
    """Return value when it is a dictionary, otherwise return an empty dictionary."""
    return value if isinstance(value, dict) else {}


def _first_meaningful(*values: Any) -> Any:
    """Return the first non-empty value."""
    for value in values:
        if value is None:
            continue
        if isinstance(value, str):
            if value.strip():
                return value.strip()
        else:
            return value
    return None


def _is_blank(value: Any) -> bool:
    """Return True when a metadata value carries no information.

    The proxy injects empty placeholders for fields it never populated — notably
    `standard_logging_object["session_id"]`, which is `""` unless
    `litellm.request_correlation_in_logs` is enabled. Those placeholders must not
    overwrite an explicit value the researcher supplied.
    """
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return False


_NESTED_METADATA_KEYS = (
    "spend_logs_metadata",
    "requester_metadata",
    "user_api_key_metadata",
    "key_metadata",
)

# Metadata containers that hold the caller's raw request headers. LiteLLM keeps the
# client's custom `x-` headers in `requester_custom_headers` and the full (auth-stripped)
# header set in `headers`.
_HEADER_CONTAINER_KEYS = ("requester_custom_headers", "headers")

# The researcher configures these in the LLM client (any client that can attach custom
# request headers; this repository's own setup uses the repo-level `opencode.json`,
# `providers.litellm.headers`). LiteLLM does not fold them into its own session chaining
# — its generic matcher is `^x-.+-session-id$`, which requires a vendor segment such as
# `x-<vendor>-session-id` — but it does preserve them verbatim for logging, so they are
# read here instead. `x-branch-id` carries the manually maintained branch/task slug and
# is the ONLY session identity: the headers act as a strict on/off switch,
# conversation-level ids chained by the gateway are ignored, and
# `research_sessions.session_id` joins directly against `repo_commits.branch`.
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "branch_id": ("x-branch-id",),
    "refactoring_stage": ("x-research-stage",),
    "project": ("x-project",),
}


def _request_header_metadata(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Map the caller's plain request headers onto canonical metadata keys."""
    standard_logging_object = _as_dict(kwargs.get("standard_logging_object"))
    litellm_params = _as_dict(kwargs.get("litellm_params"))
    containers = (
        _as_dict(standard_logging_object.get("metadata")),
        _as_dict(litellm_params.get("metadata")),
        _as_dict(kwargs.get("metadata")),
    )

    resolved: dict[str, Any] = {}
    for container in containers:
        for container_key in _HEADER_CONTAINER_KEYS:
            headers = _as_dict(container.get(container_key))
            normalized = {
                str(name).lower(): value for name, value in headers.items() if isinstance(name, str)
            }
            for canonical, aliases in _HEADER_ALIASES.items():
                for alias in aliases:
                    value = normalized.get(alias)
                    if isinstance(value, str) and value.strip():
                        resolved.setdefault(canonical, value.strip())
    return resolved


def _extract_metadata(kwargs: dict[str, Any]) -> dict[str, Any]:
    """Merge LiteLLM metadata from all known callback locations.

    Values are resolved first-meaningful-wins. An explicit `spend_logs_metadata` entry
    outranks the caller's plain request headers, which in turn fill in anything the proxy
    left blank. Blank proxy placeholders never overwrite a meaningful value.
    """
    standard_logging_object = _as_dict(kwargs.get("standard_logging_object"))
    litellm_params = _as_dict(kwargs.get("litellm_params"))
    sources = [
        _as_dict(standard_logging_object.get("metadata")),
        standard_logging_object,
        _as_dict(litellm_params.get("metadata")),
        _as_dict(kwargs.get("metadata")),
        _as_dict(kwargs.get("requester_metadata")),
    ]

    merged: dict[str, Any] = {}
    for source in sources:
        for key in _NESTED_METADATA_KEYS:
            for nested_key, nested_value in _as_dict(source.get(key)).items():
                if _is_blank(nested_value):
                    continue
                merged.setdefault(nested_key, nested_value)
        for key, value in source.items():
            # Never let a blank proxy placeholder clobber an explicit value already
            # lifted out of `spend_logs_metadata`. `standard_logging_object["session_id"]`
            # is "" unless request_correlation_in_logs is enabled, and letting it win
            # would silently drop every request at the session barrier.
            if _is_blank(value) and key in merged and not _is_blank(merged[key]):
                continue
            merged[key] = value

    # The researcher's client headers (X-Branch-ID / X-Research-Stage / X-Project) fill
    # in whatever the proxy did not supply. LiteLLM preserves them but never chains on them.
    for key, value in _request_header_metadata(kwargs).items():
        if key not in merged or _is_blank(merged[key]):
            merged[key] = value
    return merged


def _usage_value(usage: Any, field: str) -> int:
    """Extract an integer token field from object-like or dictionary-like usage data."""
    if usage is None:
        return 0

    value = getattr(usage, field, None)
    if value is None and isinstance(usage, dict):
        value = usage.get(field)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _response_choice(response_obj: Any) -> Any:
    """Return the first response choice when one is available."""
    choices = getattr(response_obj, "choices", None)
    if choices:
        return choices[0]
    return None


def _milliseconds(start: Any, end: Any) -> int | None:
    """Return elapsed milliseconds between two datetime values."""
    if isinstance(start, datetime) and isinstance(end, datetime):
        return int((end - start).total_seconds() * 1000)
    return None


def _ensure_aware(value: datetime) -> datetime:
    """Return a timezone-aware datetime value."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _ensure_schema_once() -> None:
    """Create the research schema on first use so callbacks self-initialize."""
    global _SCHEMA_READY  # noqa: PLW0603
    if _SCHEMA_READY:
        return

    ensure_schema()
    _SCHEMA_READY = True


class CoherentHubLogger(CustomLogger):
    """Custom LiteLLM logger that writes rich API telemetry to PostgreSQL."""

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        """Capture successful synchronous LLM calls and save telemetry."""
        try:
            metadata = _extract_metadata(kwargs)
            standard = _as_dict(kwargs.get("standard_logging_object"))
            model_info = _as_dict(kwargs.get("model_info"))

            # No default. The project must be declared explicitly — via the X-Project
            # header, spend_logs_metadata, or the virtual key's project alias. Falling
            # back to DEFAULT_PROJECT here would silently attribute unrelated traffic to
            # one project and make Barrier 1 unable to ever reject anything.
            project = _first_meaningful(
                metadata.get("project"),
                metadata.get("project_name"),
                metadata.get("user_api_key_project_alias"),
            )

            # Barrier 1: Project must be in the participating whitelist
            if project not in settings.participating_projects:
                return

            # The session identity comes exclusively from X-Branch-ID (or the spend-logs
            # `branch_id` key). Conversation-level ids that the gateway chains from
            # vendor `x-*-session-id` headers are deliberately NOT consulted: the
            # contract headers act as a strict on/off switch, and one research session
            # spans one branch lifecycle so that `research_sessions.session_id` joins
            # directly against `repo_commits.branch`.
            explicit_session_id = _first_meaningful(
                metadata.get("branch_id"),
                metadata.get("x-branch-id"),
            )
            explicit_stage = _first_meaningful(
                metadata.get("refactoring_stage"),
                metadata.get("stage"),
                metadata.get("x-research-stage"),
                standard.get("refactoring_stage"),
                standard.get("stage"),
            )

            # Barrier 2: Branch and stage must both be present for participating projects
            if not explicit_session_id or not explicit_stage:
                return

            stage = str(explicit_stage).strip().lower()
            if stage not in settings.valid_research_stages:
                return

            session_id = str(explicit_session_id).strip()
            timestamp = _ensure_aware(
                end_time if isinstance(end_time, datetime) else datetime.now(timezone.utc)
            )
            request_id = _first_meaningful(
                kwargs.get("litellm_call_id"),
                standard.get("request_id"),
                standard.get("id"),
                getattr(response_obj, "id", None),
            ) or str(uuid.uuid4())

            model = _first_meaningful(kwargs.get("model"), metadata.get("model"), "unknown-model")
            provider = _first_meaningful(
                kwargs.get("custom_llm_provider"),
                metadata.get("custom_llm_provider"),
                model.split("/")[0] if "/" in str(model) else None,
                "unknown",
            )
            model_version = _first_meaningful(
                getattr(response_obj, "model", None),
                model_info.get("model"),
                model,
            )

            choice = _response_choice(response_obj)
            finish_reason = _first_meaningful(getattr(choice, "finish_reason", None), "unknown")
            tool_calls_count = 0
            message = getattr(choice, "message", None)
            tool_calls = getattr(message, "tool_calls", None)
            if tool_calls:
                tool_calls_count = len(tool_calls)

            usage = getattr(response_obj, "usage", None)
            prompt_tokens = _usage_value(usage, "prompt_tokens")
            completion_tokens = _usage_value(usage, "completion_tokens")
            total_tokens = _usage_value(usage, "total_tokens") or prompt_tokens + completion_tokens

            prompt_details = getattr(usage, "prompt_tokens_details", None)
            cache_read_tokens = (
                _usage_value(prompt_details, "cached_tokens")
                or _usage_value(prompt_details, "cache_read_tokens")
                or _usage_value(usage, "cache_read_input_tokens")
                or _usage_value(usage, "cache_read_tokens")
            )
            cache_write_tokens = (
                _usage_value(prompt_details, "cache_write_tokens")
                or _usage_value(prompt_details, "cache_creation_tokens")
                or _usage_value(prompt_details, "cache_creation_input_tokens")
                or _usage_value(usage, "cache_creation_input_tokens")
                or _usage_value(usage, "cache_write_tokens")
            )

            cost = _first_meaningful(kwargs.get("response_cost"), 0.0)
            if not cost:
                hidden_params = _as_dict(getattr(response_obj, "_hidden_params", None))
                cost = _first_meaningful(hidden_params.get("response_cost"), 0.0)

            latency_ms = _milliseconds(start_time, end_time)
            ttft_ms = _milliseconds(start_time, kwargs.get("completion_start_time"))

            _ensure_schema_once()
            schema = schema_name()
            with psycopg.connect(settings.resolved_database_url()) as conn, conn.cursor() as cur:
                cur.execute(
                    f"""
                    INSERT INTO {schema}.request_events (
                        request_id, source, session_id, project, refactoring_stage, provider,
                        model, model_version, finish_reason, prompt_tokens, completion_tokens,
                        total_tokens, cache_read_tokens, cache_write_tokens, cost_usd,
                        latency_ms, ttft_ms, tool_calls_count, created_at
                    )
                    VALUES (
                        %s, 'direct_callback', %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (request_id) DO NOTHING
                    RETURNING event_id;
                    """,  # noqa: S608
                    (
                        request_id,
                        session_id,
                        project,
                        stage,
                        provider,
                        model,
                        model_version,
                        finish_reason,
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                        cache_read_tokens,
                        cache_write_tokens,
                        cost,
                        latency_ms,
                        ttft_ms,
                        tool_calls_count,
                        timestamp,
                    ),
                )
                if cur.fetchone() is None:
                    return

                cur.execute(
                    f"""
                    INSERT INTO {schema}.research_sessions (
                        session_id, project, refactoring_stage,
                        total_requests, total_tokens, total_cost_usd
                    )
                    VALUES (%s, %s, %s, 1, %s, %s)
                    ON CONFLICT (project, session_id) DO UPDATE SET
                        refactoring_stage = EXCLUDED.refactoring_stage,
                        total_requests = {schema}.research_sessions.total_requests + 1,
                        total_tokens = {schema}.research_sessions.total_tokens + EXCLUDED.total_tokens,
                        total_cost_usd = {schema}.research_sessions.total_cost_usd + EXCLUDED.total_cost_usd;
                    """,  # noqa: S608
                    (
                        session_id,
                        project,
                        stage,
                        total_tokens,
                        cost,
                    ),
                )
                conn.commit()
        except (psycopg.Error, ValueError, AttributeError, KeyError, TypeError, RuntimeError) as e:
            print(f"CoherentHubLogger error on success event: {e}", file=sys.stderr)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        """Capture successful asynchronous LLM calls without blocking the event loop."""
        await asyncio.to_thread(
            self.log_success_event,
            kwargs,
            response_obj,
            start_time,
            end_time,
        )


coherent_hub_logger = CoherentHubLogger()


def register_logger(logger: CoherentHubLogger | None = None) -> CoherentHubLogger:
    """Append a CoherentHubLogger to LiteLLM callbacks without replacing other callbacks."""
    callbacks = list(getattr(litellm, "callbacks", None) or [])
    registered = next(
        (callback for callback in callbacks if isinstance(callback, CoherentHubLogger)),
        None,
    )
    if registered is not None:
        return registered

    target = logger or coherent_hub_logger
    callbacks.append(target)
    litellm.callbacks = callbacks
    return target

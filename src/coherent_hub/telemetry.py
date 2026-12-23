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
from coherent_hub.utils.sanitization import sanitize_slug, sanitize_stage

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


_CONTRACT_KEYS = ("branch_id", "refactoring_stage", "project")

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
# is the ONLY branch identity: the three contract values act as a strict on/off switch,
# conversation-level ids chained by the gateway are ignored, and
# `research_sessions.branch_id` joins directly against `repo_commits.branch_id`.
_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "branch_id": ("x-branch-id",),
    "refactoring_stage": ("x-research-stage",),
    "project": ("x-project",),
}


def _complete_contract(values: dict[str, Any]) -> dict[str, str] | None:
    """Return the three contract fields only when all are explicitly supplied."""
    contract: dict[str, str] = {}
    for key in _CONTRACT_KEYS:
        value = values.get(key)
        if isinstance(value, str) and value.strip():
            if key in {"branch_id", "project"}:
                contract[key] = sanitize_slug(value)
            elif key == "refactoring_stage":
                contract[key] = sanitize_stage(value)
            else:
                contract[key] = value.strip()
    return contract if set(contract) == set(_CONTRACT_KEYS) else None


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


def _header_contract(kwargs: dict[str, Any]) -> dict[str, str] | None:
    """Return the contract only when all three client headers are present.

    The headers are the sole on/off switch for the direct callback. No default,
    metadata alias, or spend-logs fallback may complete a missing header.
    """
    return _complete_contract(_request_header_metadata(kwargs))


def _response_id(response_obj: Any) -> Any:
    """Return the provider response id from object-like or dictionary-like responses."""
    if isinstance(response_obj, dict):
        return response_obj.get("id")
    return getattr(response_obj, "id", None)


def _spend_log_request_id(
    kwargs: dict[str, Any], response_obj: Any, standard_logging_object: dict[str, Any]
) -> str:
    """Return the same request id LiteLLM writes to `LiteLLM_SpendLogs`.

    LiteLLM resolves the spend-log id from the provider response id first, then the
    standard logging object id, and only then the internal `litellm_call_id`. Matching
    that order is what lets `ON CONFLICT (request_id)` de-duplicate direct callback rows
    against offline gateway sync instead of counting the same request twice.

    Known divergence: for cache hits LiteLLM appends a `_cache_hit<timestamp>` suffix to
    the SpendLogs request id, which is deliberately not replicated here — response
    caching is disabled in this stack. If caching is ever enabled, cache-hit callbacks
    would de-duplicate against the original response's row (see `.ai/ROADMAP.md` item 6).
    """
    request_id = _first_meaningful(
        _response_id(response_obj),
        standard_logging_object.get("id"),
        kwargs.get("litellm_call_id"),
    )
    return str(request_id) if request_id is not None else str(uuid.uuid4())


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

    def __init__(self):
        """Initialise Logger."""
        super().__init__()
        self._dropped_events_count = 0

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        """Capture successful synchronous LLM calls and save telemetry."""
        try:
            standard = _as_dict(kwargs.get("standard_logging_object"))
            model_info = _as_dict(kwargs.get("model_info"))

            # Barrier 1: all three contract headers must be present. The headers are
            # the sole on/off switch; nothing is defaulted or filled from metadata.
            contract = _header_contract(kwargs)
            if contract is None:
                return

            project = contract["project"]
            if project not in settings.participating_projects:
                return

            # The branch identity comes exclusively from X-Branch-ID. Conversation-level
            # ids that the gateway chains from vendor `x-*-session-id` headers are
            # deliberately NOT consulted: the contract headers act as a strict on/off
            # switch, and one research session spans one branch lifecycle so that
            # `research_sessions.branch_id` joins directly against
            # `repo_commits.branch_id`.
            stage = contract["refactoring_stage"].lower()
            if stage not in settings.valid_research_stages:
                return

            branch_id = contract["branch_id"]
            timestamp = _ensure_aware(
                end_time if isinstance(end_time, datetime) else datetime.now(timezone.utc)
            )
            request_id = _spend_log_request_id(kwargs, response_obj, standard)

            model = _first_meaningful(kwargs.get("model"), "unknown-model")
            provider = _first_meaningful(
                kwargs.get("custom_llm_provider"),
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
                        request_id, source, branch_id, project, refactoring_stage, provider,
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
                        branch_id,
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
                        branch_id, project, refactoring_stage,
                        total_requests, total_tokens, total_cost_usd
                    )
                    VALUES (%s, %s, %s, 1, %s, %s)
                    ON CONFLICT (project, branch_id) DO UPDATE SET
                        refactoring_stage = EXCLUDED.refactoring_stage,
                        total_requests = {schema}.research_sessions.total_requests + 1,
                        total_tokens = {schema}.research_sessions.total_tokens + EXCLUDED.total_tokens,
                        total_cost_usd = {schema}.research_sessions.total_cost_usd + EXCLUDED.total_cost_usd;
                    """,  # noqa: S608
                    (
                        branch_id,
                        project,
                        stage,
                        total_tokens,
                        cost,
                    ),
                )
                conn.commit()
        except (psycopg.Error, ValueError, AttributeError, KeyError, TypeError, RuntimeError) as e:
            self._dropped_events_count += 1
            print(
                f"[Coherent Hub Warning] Telemetry event dropped due to database/runtime error: {e} "
                f"(total dropped this session: {self._dropped_events_count})",
                file=sys.stderr,
            )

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

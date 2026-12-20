"""Session identity derivation for Coherent Hub telemetry.

Neither the LiteLLM proxy nor the gateway spend logs guarantee a client-supplied
`session_id` — Cline and most OpenAI-compatible clients send none. Falling back to
`request_id` makes every request its own session and destroys the multi-request session
boundaries the research question depends on, so an explicit session_id is preferred and
a fixed time window over (actor, project, stage) is used otherwise.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from coherent_hub.config import settings

ANONYMOUS_ACTOR = "anonymous"
UNKNOWN_LABEL = "unknown"


def _ensure_aware(value: datetime) -> datetime:
    """Return a timezone-aware datetime value."""
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def session_window(timestamp: datetime, window_minutes: int | None = None) -> str:
    """Return an ISO label for the fixed time window containing `timestamp`."""
    minutes = settings.session_window_minutes if window_minutes is None else window_minutes
    seconds = max(1, int(minutes)) * 60
    epoch = int(_ensure_aware(timestamp).timestamp())
    bucket = epoch - (epoch % seconds)
    return datetime.fromtimestamp(bucket, tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def derive_session_id(
    timestamp: datetime,
    *,
    explicit: Any = None,
    actor: Any = None,
    project: Any = None,
    stage: Any = None,
    window_minutes: int | None = None,
) -> str:
    """Return the session identity for a single request event.

    Priority: an explicit session_id supplied by the client or proxy, otherwise a fixed
    time-window bucket scoped to actor + project + stage so that the many requests of one
    agent task roll up into a single `research_sessions` row.
    """
    if explicit is not None:
        text = explicit.strip() if isinstance(explicit, str) else str(explicit)
        if text:
            return text

    parts = (
        str(actor).strip() if actor else ANONYMOUS_ACTOR,
        str(project).strip() if project else UNKNOWN_LABEL,
        str(stage).strip() if stage else UNKNOWN_LABEL,
        session_window(timestamp, window_minutes),
    )
    return ":".join(part or UNKNOWN_LABEL for part in parts)

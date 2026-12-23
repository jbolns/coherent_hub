"""Input sanitization utilities for Coherent Hub telemetry and git reconciliation."""

import re
from typing import Any

# Permitted character set for branch identifiers and project slugs:
# Alphanumeric, hyphens, underscores, forward slashes (for feature/fix prefixes), and dots.
_SAFE_SLUG_RE = re.compile(r"[^A-Za-z0-9_\-/.]")


def sanitize_slug(value: Any, max_length: int = 255) -> str:
    """Sanitize and truncate a branch id, project name, or stage string.

    Removes control characters, newlines, and unsafe symbols, ensuring the string
    is safe for database storage and display.
    """
    if not isinstance(value, str):
        return ""

    # Strip whitespace
    cleaned = value.strip()
    if not cleaned:
        return ""

    # Replace unsafe characters with hyphens or remove them
    cleaned = _SAFE_SLUG_RE.sub("-", cleaned)

    # Collapse multiple consecutive hyphens or slashes if needed, and truncate
    return cleaned[:max_length]


def sanitize_stage(value: Any) -> str:
    """Return a lowercased, sanitized refactoring stage string."""
    if not isinstance(value, str):
        return ""
    return sanitize_slug(value, max_length=100).lower()

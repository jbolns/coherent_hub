"""LiteLLM telemetry ingestion handler for Coherent Hub.

Hooks into LiteLLM success events to passively capture API requests, token usage,
costs, timing, finish reasons, provider info, and session metadata, persisting
them into `request_events` while auto-bootstrapping and updating `research_sessions`.
"""

import sys
from datetime import datetime

import litellm
import psycopg
from litellm.integrations.custom_logger import CustomLogger

from coherent_hub.config import settings


class CoherentHubLogger(CustomLogger):
    """Custom LiteLLM logger that writes telemetry and bootstraps sessions in PostgreSQL."""

    def log_success_event(self, kwargs, response_obj, start_time, end_time):
        """Capture successful synchronous LLM calls, saves telemetry, and upserts sessions."""
        try:
            metadata = kwargs.get("metadata", {}) or {}
            standard_logging_object = kwargs.get("standard_logging_object", {})

            # Extract session and project information
            session_id = (
                metadata.get("session_id")
                or standard_logging_object.get("session_id")
                or "default_session"
            )
            project = (
                metadata.get("project")
                or standard_logging_object.get("project")
                or "default_project"
            )
            refactoring_stage = (
                metadata.get("stage") or metadata.get("refactoring_stage") or "baseline"
            )

            # Extract model and provider info
            model = kwargs.get("model", "unknown-model")
            provider = kwargs.get("custom_llm_provider") or (
                model.split("/")[0] if "/" in model else "unknown"
            )

            model_version = "unknown"
            if response_obj and hasattr(response_obj, "model"):
                model_version = response_obj.model

            # Extract finish reason and tool call counts safely
            finish_reason = "unknown"
            tool_calls_count = 0
            if (
                response_obj
                and hasattr(response_obj, "choices")
                and response_obj.choices
            ):
                first_choice = response_obj.choices[0]
                finish_reason = (
                    getattr(first_choice, "finish_reason", "unknown") or "unknown"
                )
                message = getattr(first_choice, "message", None)
                if message and hasattr(message, "tool_calls") and message.tool_calls:
                    tool_calls_count = len(message.tool_calls)

            # Extract token usage and caching details
            usage = getattr(response_obj, "usage", {}) if response_obj else {}
            prompt_tokens = getattr(usage, "prompt_tokens", 0) or usage.get(
                "prompt_tokens", 0
            )
            completion_tokens = getattr(usage, "completion_tokens", 0) or usage.get(
                "completion_tokens", 0
            )
            total_tokens = prompt_tokens + completion_tokens

            cache_read_tokens = 0
            cache_write_tokens = 0
            prompt_tokens_details = getattr(usage, "prompt_tokens_details", None)
            if prompt_tokens_details:
                cache_read_tokens = (
                    getattr(prompt_tokens_details, "cached_tokens", 0) or 0
                )

            cost = kwargs.get("response_cost", 0.0)
            if not cost and response_obj:
                try:
                    cost = litellm.completion_cost(completion_response=response_obj)
                except (ValueError, AttributeError, KeyError, TypeError):
                    cost = 0.0

            latency_ms = 0
            if start_time and end_time:
                latency_ms = int((end_time - start_time).total_seconds() * 1000)

            ttft_ms = metadata.get("ttft_ms") or kwargs.get("ttft_ms")

            target_time = end_time or start_time
            timestamp = (
                datetime.fromtimestamp(
                    target_time.timestamp(), tz=datetime.now().astimezone().tzinfo
                )
                if target_time
                else datetime.now(tz=datetime.now().astimezone().tzinfo)
            )

            db_url = (
                settings.database_url.get_secret_value()
                if hasattr(settings.database_url, "get_secret_value")
                else str(settings.database_url)
            )

            with psycopg.connect(db_url) as conn, conn.cursor() as cur:
                # 1. Insert individual request event
                cur.execute(
                    """
                    INSERT INTO ai_research.request_events
                        (session_id, project, provider, model, model_version, finish_reason,
                         prompt_tokens, completion_tokens, total_tokens, cache_read_tokens,
                         cache_write_tokens, cost_usd, latency_ms, ttft_ms, tool_calls_count, created_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        session_id,
                        project,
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

                # 2. Auto-bootstrap or update session aggregate
                cur.execute(
                    """
                    INSERT INTO ai_research.research_sessions
                        (session_id, project, refactoring_stage, first_seen, last_seen, total_requests, total_tokens, total_cost_usd)
                    VALUES (%s, %s, %s, %s, %s, 1, %s, %s)
                    ON CONFLICT (session_id) DO UPDATE SET
                        last_seen = GREATEST(ai_research.research_sessions.last_seen, EXCLUDED.last_seen),
                        first_seen = LEAST(ai_research.research_sessions.first_seen, EXCLUDED.first_seen),
                        total_requests = ai_research.research_sessions.total_requests + 1,
                        total_tokens = ai_research.research_sessions.total_tokens + EXCLUDED.total_tokens,
                        total_cost_usd = ai_research.research_sessions.total_cost_usd + EXCLUDED.total_cost_usd;
                    """,
                    (
                        session_id,
                        project,
                        refactoring_stage,
                        timestamp,
                        timestamp,
                        total_tokens,
                        cost,
                    ),
                )
                conn.commit()
        except (psycopg.Error, ValueError, AttributeError, KeyError, TypeError) as e:
            print(f"CoherentHubLogger error on success event: {e}", file=sys.stderr)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        """Capture successful asynchronous LLM calls (acompletion)."""
        self.log_success_event(kwargs, response_obj, start_time, end_time)


# Initialize and register the custom logger globally when imported
_hub_logger = CoherentHubLogger()
litellm.callbacks = [_hub_logger]

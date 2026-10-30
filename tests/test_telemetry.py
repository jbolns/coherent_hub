"""Integration test for Coherent Hub LiteLLM telemetry logging."""

import litellm
import psycopg

from coherent_hub.config import settings
from coherent_hub.telemetry import CoherentHubLogger  # noqa: F401 (Ensures logger is registered)


def test_telemetry_logging_flow():
    """Verify that a LiteLLM call correctly triggers the custom logger and persists to PostgreSQL."""
    # Enable LiteLLM's built-in mock response mode (skips live API calls)
    litellm.mock_completion = True

    test_session_id = "test-session-verification-001"
    test_project = "coherent_hub"
    test_stage = "testing"

    # Execute a completion call with required metadata
    litellm.completion(
        model="gpt-4o",
        messages=[{"role": "user", "content": "Verify telemetry pipeline"}],
        metadata={
            "project": test_project,
            "stage": test_stage,
            "session_id": test_session_id,
        },
    )

    # Disable mock mode
    litellm.mock_completion = False

    # Query PostgreSQL to confirm the event and session were successfully logged
    db_url = (
        settings.database_url.get_secret_value()
        if hasattr(settings.database_url, "get_secret_value")
        else str(settings.database_url)
    )

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        # Check request_events
        cur.execute(
            """
            SELECT session_id, project, refactoring_stage, total_tokens
            FROM ai_research.request_events
            WHERE session_id = %s;
            """,
            (test_session_id,),
        )
        event_row = cur.fetchone()
        assert event_row is not None, "Telemetry event was not written to request_events."
        assert event_row[0] == test_session_id
        assert event_row[1] == test_project
        assert event_row[2] == test_stage

        # Check research_sessions auto-bootstrap
        cur.execute(
            """
            SELECT session_id, project, refactoring_stage, total_requests
            FROM ai_research.research_sessions
            WHERE session_id = %s;
            """,
            (test_session_id,),
        )
        session_row = cur.fetchone()
        assert session_row is not None, "Research session was not auto-bootstrapped."
        assert session_row[3] >= 1, "Session total_requests count is incorrect."


def test_real_cline_telemetry_payload():
    """Verify that pre-existing Cline telemetry exists and satisfies structural and data expectations."""
    db_url = (
        settings.database_url.get_secret_value()
        if hasattr(settings.database_url, "get_secret_value")
        else str(settings.database_url)
    )

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        # 1. Verify table existence and basic schema availability
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'ai_research'
              AND table_name IN ('request_events', 'research_sessions', 'repo_commits');
            """
        )
        existing_tables = {row[0] for row in cur.fetchall()}
        required_tables = {"request_events", "research_sessions", "repo_commits"}
        missing_tables = required_tables - existing_tables
        assert not missing_tables, f"Missing required database tables: {missing_tables}"

        # 2. Query for a recent request event (assuming Cline has run at least once)
        cur.execute(
            """
            SELECT session_id, project, refactoring_stage, provider, model, total_tokens, tool_calls_count
            FROM ai_research.request_events
            ORDER BY created_at DESC
            LIMIT 1;
            """
        )
        row = cur.fetchone()

        assert row is not None, (
            "No telemetry events found in ai_research.request_events. "
            "Run a Cline session first to generate real data for validation."
        )

        session_id, project, refactoring_stage, provider, model, total_tokens, tool_calls_count = (
            row
        )

        # 3. Assert that critical fields populated from Cline / LiteLLM are non-empty and valid
        assert session_id and session_id.strip(), "Logged session_id is empty or null."
        assert project and project.strip(), "Logged project name is empty or null."
        assert refactoring_stage and refactoring_stage.strip(), (
            "Logged refactoring_stage is empty or null."
        )
        assert provider and provider.strip(), "Logged provider is empty or null."
        assert model and model.strip(), "Logged model name is empty or null."
        assert total_tokens > 0, "Expected total_tokens to be greater than 0 for a real LLM call."
        assert tool_calls_count is not None and tool_calls_count >= 0, (
            "Logged tool_calls_count is invalid."
        )

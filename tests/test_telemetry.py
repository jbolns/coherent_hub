"""Header-contract tests for Coherent Hub request telemetry.

Request telemetry is admitted only when the caller names an explicit session and stage.
Two equivalent ways to supply them are supported:

1. **Client headers** (the researcher's live setup) — configured in Cline's "custom
   headers" field, they arrive verbatim and LiteLLM preserves them for logging in
   `standard_logging_object["metadata"]["requester_custom_headers"]` and
   `litellm_params["metadata"]["headers"]`:

       X-Session-ID: <task-id>
       X-Research-Stage: <stage>
       X-Project: <project>

   All three are required. There is deliberately **no** project default: a request with
   session and stage but no project fails Barrier 1 rather than being silently attributed
   to `DEFAULT_PROJECT`, which is what keeps data from different projects from mixing.

2. **Spend-logs metadata** — a single LiteLLM header carrying JSON, parsed by the proxy
   into `metadata["spend_logs_metadata"]`:

       x-litellm-spend-logs-metadata: {"session_id": "<task>", "refactoring_stage":
                                       "<stage>", "project": "<project>"}

When both are present the spend-logs entry wins, because it is the more specific
per-request override. Omitting both switches telemetry off, so absence is asserted as
carefully as presence.

LiteLLM never *chains* on `x-session-id`: its generic matcher is `^x-.+-session-id$`,
which requires a vendor segment such as `x-claude-code-session-id`. It does preserve the
header, which is why `telemetry` reads it out of the logging metadata itself.

Assertions are keyed on the unique `litellm_call_id` rather than on row counts, because
this gateway serves live traffic while the suite runs.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from litellm.types.utils import Choices, Message, ModelResponse, Usage

from coherent_hub.config import settings
from coherent_hub.telemetry import (
    CoherentHubLogger,
    _extract_metadata,
    _request_header_metadata,
)

TEST_PROJECT = "coherent_hub"
TEST_STAGE = "testing"
OUTSIDER_PROJECT = "coherent_hub_not_participating"

requires_participation = pytest.mark.skipif(
    TEST_PROJECT not in settings.participating_projects,
    reason=f"{TEST_PROJECT!r} is absent from PARTICIPATING_PROJECTS, so telemetry is off.",
)


@pytest.fixture
def db_url() -> str:
    """Return the configured research database connection string."""
    return settings.resolved_database_url()


@pytest.fixture
def cleanup(db_url: str):
    """Yield a registrar that removes everything a test writes, keyed by call id."""
    call_ids: list[str] = []
    session_ids: list[str] = []

    def _register(kwargs: dict[str, Any], session_id: str | None = None) -> dict[str, Any]:
        """Record a callback payload, and optionally its session, for later removal."""
        call_ids.append(kwargs["litellm_call_id"])
        if session_id is not None:
            session_ids.append(session_id)
        return kwargs

    yield _register

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        if call_ids:
            cur.execute(
                "DELETE FROM ai_research.request_events WHERE request_id = ANY(%s);",
                (call_ids,),
            )
        if session_ids:
            cur.execute(
                "DELETE FROM ai_research.research_sessions WHERE session_id = ANY(%s);",
                (session_ids,),
            )
        conn.commit()


def _sentinel(prefix: str) -> str:
    """Return a unique session id so concurrent runs never collide."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _proxy_kwargs(
    spend_logs_metadata: dict[str, Any] | None = None,
    *,
    request_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Build success-callback kwargs shaped exactly as the LiteLLM proxy delivers them.

    `standard_logging_object["session_id"]` is an empty string unless
    `litellm.request_correlation_in_logs` is enabled. That blank placeholder used to
    overwrite the header-supplied session id during the metadata merge, which silently
    dropped every request at the session barrier.

    `request_headers` reproduces both places LiteLLM keeps the caller's headers: the
    custom `x-` subset in `requester_custom_headers`, and the full auth-stripped set in
    `headers`.
    """
    slo_metadata: dict[str, Any] = {}
    lp_metadata: dict[str, Any] = {}
    if spend_logs_metadata is not None:
        slo_metadata["spend_logs_metadata"] = spend_logs_metadata
        lp_metadata["spend_logs_metadata"] = spend_logs_metadata
    if request_headers is not None:
        lowered = {name.lower(): value for name, value in request_headers.items()}
        slo_metadata["requester_custom_headers"] = {
            name: value for name, value in lowered.items() if name.startswith("x-")
        }
        lp_metadata["headers"] = {"host": "localhost:4000", "content-type": "application/json", **lowered}
    return {
        "litellm_call_id": f"call-{uuid.uuid4()}",
        "model": "gemini/gemini-3.5-flash-lite",
        "custom_llm_provider": "gemini",
        "response_cost": 0.0,
        "litellm_params": {"metadata": lp_metadata},
        "standard_logging_object": {"session_id": "", "metadata": slo_metadata},
    }


def _cline_headers(
    session_id: str, stage: str, project: str | None = TEST_PROJECT
) -> dict[str, str]:
    """Return the custom headers the researcher configures in Cline.

    Pass `project=None` to omit `X-Project`, which is how a request arrives with session
    and stage context but no project declaration.
    """
    headers = {"X-Session-ID": session_id, "X-Research-Stage": stage}
    if project is not None:
        headers["X-Project"] = project
    return headers


def _response_obj() -> ModelResponse:
    """Return a minimal successful chat completion response."""
    return ModelResponse(
        id=f"chatcmpl-{uuid.uuid4()}",
        choices=[
            Choices(finish_reason="stop", index=0, message=Message(content="OK", role="assistant"))
        ],
        created=1700000000,
        model="gemini/gemini-3.5-flash-lite",
        usage=Usage(prompt_tokens=8, completion_tokens=1, total_tokens=9),
    )


def _one_second_window() -> tuple[datetime, datetime]:
    """Return a start and end time pair one second apart."""
    end_time = datetime.now(timezone.utc)
    return end_time - timedelta(seconds=1), end_time


def _event_for_call(db_url: str, call_id: str) -> tuple | None:
    """Return the request event stored for one LiteLLM call id, if any."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT session_id, project, refactoring_stage, source, provider,
                   total_tokens, finish_reason
            FROM ai_research.request_events
            WHERE request_id = %s;
            """,
            (call_id,),
        )
        return cur.fetchone()


def _session_row(db_url: str, session_id: str) -> tuple | None:
    """Return the research session rollup stored for one session id, if any."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT project, refactoring_stage, total_requests, total_tokens
            FROM ai_research.research_sessions
            WHERE session_id = %s;
            """,
            (session_id,),
        )
        return cur.fetchone()


def test_blank_proxy_session_id_does_not_clobber_header_value():
    """The proxy's blank session_id placeholder must not overwrite the header value."""
    session_id = _sentinel("merge")
    kwargs = _proxy_kwargs(
        {"session_id": session_id, "refactoring_stage": TEST_STAGE, "project": TEST_PROJECT}
    )

    merged = _extract_metadata(kwargs)

    assert merged["session_id"] == session_id, (
        "standard_logging_object['session_id'] == '' clobbered the explicit session id."
    )
    assert merged["refactoring_stage"] == TEST_STAGE
    assert merged["project"] == TEST_PROJECT


def test_request_header_metadata_maps_cline_aliases():
    """Cline's custom headers map onto the canonical metadata keys, case-insensitively."""
    kwargs = _proxy_kwargs(request_headers=_cline_headers("task-42", "baseline"))

    resolved = _request_header_metadata(kwargs)

    assert resolved == {
        "session_id": "task-42",
        "refactoring_stage": "baseline",
        "project": TEST_PROJECT,
    }


def test_request_header_metadata_omits_absent_project():
    """A request without X-Project yields no project key at all."""
    kwargs = _proxy_kwargs(
        request_headers=_cline_headers("task-42", "baseline", project=None)
    )

    resolved = _request_header_metadata(kwargs)

    assert resolved == {"session_id": "task-42", "refactoring_stage": "baseline"}
    assert "project" not in resolved


def test_cline_headers_fill_metadata_left_blank_by_proxy():
    """Client headers supply the session and stage the proxy left empty."""
    kwargs = _proxy_kwargs(request_headers=_cline_headers("task-42", "baseline"))

    merged = _extract_metadata(kwargs)

    assert merged["session_id"] == "task-42", (
        "x-session-id was not lifted out of the preserved request headers."
    )
    assert merged["refactoring_stage"] == "baseline"


@requires_participation
def test_cline_custom_headers_capture_request_and_session(cleanup, db_url):
    """X-Session-ID and X-Research-Stage alone are enough to capture a request."""
    session_id = _sentinel("clinehdr")
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_cline_headers(session_id, TEST_STAGE)),
        session_id,
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    event = _event_for_call(db_url, kwargs["litellm_call_id"])
    assert event is not None, "Request carrying only Cline custom headers was not captured."
    assert event[0] == session_id
    assert event[1] == TEST_PROJECT
    assert event[2] == TEST_STAGE
    assert event[3] == "direct_callback"

    session = _session_row(db_url, session_id)
    assert session is not None, "Research session was not auto-bootstrapped."
    assert session[2] == 1


@requires_participation
def test_spend_logs_metadata_outranks_custom_headers(cleanup, db_url):
    """The specific per-request spend-logs entry wins over ambient client headers."""
    header_session = _sentinel("ambient")
    override_session = _sentinel("override")
    kwargs = cleanup(
        _proxy_kwargs(
            {"session_id": override_session, "refactoring_stage": TEST_STAGE},
            request_headers=_cline_headers(header_session, "baseline"),
        ),
        override_session,
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    event = _event_for_call(db_url, kwargs["litellm_call_id"])
    assert event is not None
    assert event[0] == override_session, "spend_logs_metadata did not outrank the headers."
    assert _event_for_call(db_url, header_session) is None


@requires_participation
def test_header_contract_captures_request_and_session(cleanup, db_url):
    """A header carrying session, stage and project yields one event and one rollup."""
    session_id = _sentinel("capture")
    kwargs = cleanup(
        _proxy_kwargs(
            {
                "session_id": session_id,
                "refactoring_stage": TEST_STAGE,
                "project": TEST_PROJECT,
            }
        ),
        session_id,
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    event = _event_for_call(db_url, kwargs["litellm_call_id"])
    assert event is not None, "Header-bearing request was not written to request_events."
    assert event[0] == session_id
    assert event[1] == TEST_PROJECT
    assert event[2] == TEST_STAGE
    assert event[3] == "direct_callback"
    assert event[4] == "gemini"
    assert event[5] == 9
    assert event[6] == "stop"

    session = _session_row(db_url, session_id)
    assert session is not None, "Research session was not auto-bootstrapped."
    assert session[0] == TEST_PROJECT
    assert session[1] == TEST_STAGE
    assert session[2] == 1
    assert session[3] == 9

    # Replaying the same LiteLLM call id must neither duplicate the event nor inflate
    # the rollup, because the session increment is guarded by the request_id upsert.
    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)
    replayed = _session_row(db_url, session_id)
    assert replayed[2] == 1, "Replayed callback inflated the session rollup."


@requires_participation
def test_missing_header_writes_nothing(cleanup, db_url):
    """Neither contract present switches telemetry off: nothing may be stored."""
    kwargs = cleanup(_proxy_kwargs())
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request carrying no session header of either kind was captured."
    )


@requires_participation
def test_stage_header_without_session_header_writes_nothing(cleanup, db_url):
    """A stage header alone is not enough; the session header must be present too."""
    kwargs = cleanup(_proxy_kwargs(request_headers={"X-Research-Stage": TEST_STAGE}))
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request carrying only X-Research-Stage was captured."
    )


@requires_participation
def test_session_and_stage_headers_without_project_writes_nothing(cleanup, db_url):
    """Session and stage alone must fail Barrier 1; project is never defaulted."""
    assert settings.default_project in settings.participating_projects, (
        "This test only proves anything if DEFAULT_PROJECT would otherwise have been "
        "accepted by Barrier 1."
    )
    kwargs = cleanup(
        _proxy_kwargs(
            request_headers=_cline_headers(_sentinel("noproject"), TEST_STAGE, project=None)
        )
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request with session and stage but no project was captured. Project must be "
        "declared explicitly, not defaulted to DEFAULT_PROJECT."
    )


@requires_participation
def test_session_id_without_stage_writes_nothing(cleanup, db_url):
    """A session id alone is not enough; the stage must be present too."""
    kwargs = cleanup(_proxy_kwargs({"session_id": _sentinel("nostage"), "project": TEST_PROJECT}))
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request carrying a session id but no refactoring_stage was captured."
    )


@requires_participation
def test_stage_outside_whitelist_writes_nothing(cleanup, db_url):
    """A stage outside VALID_RESEARCH_STAGES must be rejected."""
    kwargs = cleanup(
        _proxy_kwargs(
            {
                "session_id": _sentinel("badstage"),
                "refactoring_stage": "not-a-research-stage",
                "project": TEST_PROJECT,
            }
        )
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request carrying an unrecognised refactoring_stage was captured."
    )


@requires_participation
def test_non_participating_project_writes_nothing(cleanup, db_url):
    """A project outside PARTICIPATING_PROJECTS must be rejected before anything else."""
    assert OUTSIDER_PROJECT not in settings.participating_projects
    kwargs = cleanup(
        _proxy_kwargs(
            {
                "session_id": _sentinel("outsider"),
                "refactoring_stage": TEST_STAGE,
                "project": OUTSIDER_PROJECT,
            }
        )
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, _response_obj(), start_time, end_time)

    assert _event_for_call(db_url, kwargs["litellm_call_id"]) is None, (
        "Request from a non-participating project was captured."
    )


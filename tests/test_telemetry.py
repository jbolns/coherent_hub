"""Header-contract tests for Coherent Hub request telemetry.

Request telemetry is admitted only when the caller names an explicit branch id and
stage — the contract headers act as a strict on/off switch, and `X-Branch-ID` is the
ONLY branch identity (no `X-Session-ID` fallback, no conversation-level ids chained
by the gateway). The direct callback requires **client headers** (the researcher's
live setup) — configured in the LLM client, they arrive verbatim and LiteLLM preserves
them for logging in
`standard_logging_object["metadata"]["requester_custom_headers"]` and
`litellm_params["metadata"]["headers"]`:

    X-Branch-ID: <branch-or-task-slug>
    X-Research-Stage: <stage>
    X-Project: <project>

One research session spans one branch lifecycle, so `research_sessions.branch_id`
holds the branch slug and joins directly against `repo_commits.branch_id`. All three
fields are required. There is deliberately **no** project default: a request with
branch and stage but no project fails Barrier 1 rather than being silently attributed
to a default project, which is what keeps data from different projects mixing.

`metadata["spend_logs_metadata"]` is not a substitute for the headers in the direct
callback: a request without all three headers is dropped even if that metadata object
is complete, and its values never override or complete the headers. Offline gateway
spend-log sync only sees `spend_logs_metadata`, because LiteLLM does not persist
ordinary `X-*` headers in spend logs.

LiteLLM chains vendor-pattern headers (`^x-.+-session-id$`, e.g. `x-<vendor>-session-id`)
into `metadata["session_id"]`; telemetry deliberately ignores that value — only
`branch_id` / `x-branch-id` establishes branch identity, which never matches the
chaining pattern and therefore always survives verbatim.

Assertions are keyed on the response id, which is the request id LiteLLM writes to
`LiteLLM_SpendLogs` and what `ON CONFLICT (request_id)` de-duplicates on.
"""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
import pytest
from litellm.types.utils import Choices, Message, ModelResponse, Usage

from coherent_hub.config import Settings, settings
from coherent_hub.kpi.schema import schema_name
from coherent_hub.telemetry import (
    CoherentHubLogger,
    _header_contract,
    _request_header_metadata,
    _spend_log_request_id,
)

TEST_PROJECT = "coherent_hub"
TEST_STAGE = "testing"
OUTSIDER_PROJECT = "coherent_hub_not_participating"
TEST_SCHEMA = schema_name()

requires_participation = pytest.mark.skipif(
    TEST_PROJECT not in settings.participating_projects,
    reason=f"{TEST_PROJECT!r} is absent from PARTICIPATING_PROJECTS, so telemetry is off.",
)


def test_default_participating_projects_is_hub():
    """The hub itself is the default participating project."""
    assert Settings.model_fields["participating_projects"].default == [TEST_PROJECT]


@pytest.fixture
def db_url() -> str:
    """Return the configured research database connection string."""
    return settings.resolved_database_url()


@pytest.fixture
def cleanup(db_url: str):
    """Yield a registrar that removes everything a test writes, keyed by branch id."""
    call_ids: list[str] = []
    branch_ids: list[str] = []

    def _register(kwargs: dict[str, Any], branch_id: str | None = None) -> dict[str, Any]:
        """Record a callback payload, and optionally its branch, for later removal."""
        call_ids.append(kwargs["litellm_call_id"])
        if branch_id is not None:
            branch_ids.append(branch_id)
        return kwargs

    yield _register

    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        if call_ids or branch_ids:
            cur.execute(
                f"""
                DELETE FROM {TEST_SCHEMA}.request_events
                WHERE request_id = ANY(%s) OR branch_id = ANY(%s);
                """,  # noqa: S608
                (call_ids, branch_ids),
            )
        if branch_ids:
            cur.execute(
                f"DELETE FROM {TEST_SCHEMA}.research_sessions WHERE branch_id = ANY(%s);",  # noqa: S608
                (branch_ids,),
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
    `litellm.request_correlation_in_logs` is enabled.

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
        lp_metadata["headers"] = {
            "host": "localhost:4000",
            "content-type": "application/json",
            **lowered,
        }
    return {
        "litellm_call_id": f"call-{uuid.uuid4()}",
        "model": "gemini/gemini-3.5-flash-lite",
        "custom_llm_provider": "gemini",
        "response_cost": 0.0,
        "litellm_params": {"metadata": lp_metadata},
        "standard_logging_object": {"session_id": "", "metadata": slo_metadata},
    }


def _contract_headers(
    branch_id: str, stage: str, project: str | None = TEST_PROJECT
) -> dict[str, str]:
    """Return the contract headers the researcher configures in the LLM client.

    Pass `project=None` to omit `X-Project`, which is how a request arrives with branch
    and stage context but no project declaration.
    """
    headers = {"X-Branch-ID": branch_id, "X-Research-Stage": stage}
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


def _event_for_request(db_url: str, request_id: str) -> tuple | None:
    """Return the request event stored for one request id, if any."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT branch_id, project, refactoring_stage, source, provider,
                   total_tokens, finish_reason
            FROM {TEST_SCHEMA}.request_events
            WHERE request_id = %s;
            """,  # noqa: S608
            (request_id,),
        )
        return cur.fetchone()


def _session_row(db_url: str, branch_id: str) -> tuple | None:
    """Return the research session rollup stored for one branch id, if any."""
    with psycopg.connect(db_url) as conn, conn.cursor() as cur:
        cur.execute(
            f"""
            SELECT project, refactoring_stage, total_requests, total_tokens
            FROM {TEST_SCHEMA}.research_sessions
            WHERE branch_id = %s;
            """,  # noqa: S608
            (branch_id,),
        )
        return cur.fetchone()


def test_contract_ignores_blank_proxy_session_id_placeholder():
    """The proxy's blank session_id placeholder must not affect the header contract."""
    branch_id = _sentinel("merge")
    kwargs = _proxy_kwargs(request_headers=_contract_headers(branch_id, TEST_STAGE))

    contract = _header_contract(kwargs)

    assert contract == {
        "branch_id": branch_id,
        "refactoring_stage": TEST_STAGE,
        "project": TEST_PROJECT,
    }


def test_request_header_metadata_maps_contract_aliases():
    """The contract headers map onto the canonical metadata keys, case-insensitively."""
    kwargs = _proxy_kwargs(request_headers=_contract_headers("task-42", "baseline"))

    resolved = _request_header_metadata(kwargs)

    assert resolved == {
        "branch_id": "task-42",
        "refactoring_stage": "baseline",
        "project": TEST_PROJECT,
    }


def test_request_header_metadata_omits_absent_project():
    """A request without X-Project yields no project key at all."""
    kwargs = _proxy_kwargs(request_headers=_contract_headers("task-42", "baseline", project=None))

    resolved = _request_header_metadata(kwargs)

    assert resolved == {"branch_id": "task-42", "refactoring_stage": "baseline"}
    assert "project" not in resolved


def test_request_header_metadata_ignores_session_id_header():
    """X-Session-ID is not part of the contract and maps to nothing."""
    kwargs = _proxy_kwargs(
        request_headers={
            "X-Session-ID": "task-42",
            "X-Research-Stage": "baseline",
            "X-Project": TEST_PROJECT,
        }
    )

    resolved = _request_header_metadata(kwargs)

    assert "session_id" not in resolved
    assert "branch_id" not in resolved


def test_request_id_matches_litellm_spend_logs_priority():
    """The callback's request id must match the id LiteLLM writes to SpendLogs."""
    response = _response_obj()
    kwargs = _proxy_kwargs(request_headers=_contract_headers("task-42", TEST_STAGE))
    kwargs["standard_logging_object"]["id"] = "slo-id"

    request_id = _spend_log_request_id(kwargs, response, kwargs["standard_logging_object"])

    assert request_id == response.id
    assert request_id != kwargs["litellm_call_id"]


@requires_participation
def test_contract_headers_capture_request_and_session(cleanup, db_url):
    """X-Branch-ID, X-Research-Stage and X-Project alone capture a request."""
    branch_id = _sentinel("contracthdr")
    response = _response_obj()
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_contract_headers(branch_id, TEST_STAGE)),
        branch_id,
    )
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    event = _event_for_request(db_url, response.id)
    assert event is not None, "Request carrying only the contract headers was not captured."
    assert event[0] == branch_id
    assert event[1] == TEST_PROJECT
    assert event[2] == TEST_STAGE
    assert event[3] == "direct_callback"

    session = _session_row(db_url, branch_id)
    assert session is not None, "Research session was not auto-bootstrapped."
    assert session[2] == 1


@requires_participation
def test_spend_logs_metadata_does_not_override_headers(cleanup, db_url):
    """Contract headers are authoritative; spend_logs_metadata cannot retarget a request."""
    header_branch = _sentinel("ambient")
    override_branch = _sentinel("override")
    kwargs = _proxy_kwargs(
        {
            "branch_id": override_branch,
            "refactoring_stage": "readability",
            "project": OUTSIDER_PROJECT,
        },
        request_headers=_contract_headers(header_branch, "baseline"),
    )
    cleanup(kwargs, header_branch)
    cleanup(kwargs, override_branch)
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    event = _event_for_request(db_url, response.id)
    assert event is not None
    assert event[0] == header_branch, "spend_logs_metadata overrode the contract headers."
    assert event[1] == TEST_PROJECT
    assert event[2] == "baseline"
    assert _session_row(db_url, override_branch) is None


@requires_participation
def test_spend_logs_metadata_without_headers_writes_nothing(cleanup, db_url):
    """A complete spend-logs metadata object cannot turn telemetry on without the headers."""
    override_branch = _sentinel("metadataonly")
    kwargs = cleanup(
        _proxy_kwargs(
            {
                "branch_id": override_branch,
                "refactoring_stage": TEST_STAGE,
                "project": TEST_PROJECT,
            }
        ),
        override_branch,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "spend_logs_metadata activated telemetry without the contract headers."
    )
    assert _session_row(db_url, override_branch) is None


@requires_participation
def test_session_id_sources_are_ignored(cleanup, db_url):
    """Session-id sources never establish identity: the branch slug is the only key.

    LiteLLM chains vendor `x-*-session-id` headers into `metadata["session_id"]` and
    preserves a plain `X-Session-ID`; both must be ignored in favour of `X-Branch-ID`,
    which is what keeps the contract headers a strict on/off switch.
    """
    branch_id = _sentinel("branchwins")
    ignored_session = _sentinel("ignoredsession")
    kwargs = cleanup(
        _proxy_kwargs(
            {
                "session_id": ignored_session,
                "refactoring_stage": TEST_STAGE,
                "project": TEST_PROJECT,
            },
            request_headers={
                "X-Branch-ID": branch_id,
                "X-Session-ID": ignored_session,
                "X-Research-Stage": TEST_STAGE,
                "X-Project": TEST_PROJECT,
            },
        ),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    event = _event_for_request(db_url, response.id)
    assert event is not None
    assert event[0] == branch_id, "Session-id sources were not ignored in favour of X-Branch-ID."
    assert _session_row(db_url, ignored_session) is None


@requires_participation
def test_session_id_header_without_branch_writes_nothing(cleanup, db_url):
    """X-Session-ID is not a substitute for X-Branch-ID: telemetry stays off."""
    ignored_session = _sentinel("sessiononly")
    kwargs = cleanup(
        _proxy_kwargs(
            request_headers={
                "X-Session-ID": ignored_session,
                "X-Research-Stage": TEST_STAGE,
                "X-Project": TEST_PROJECT,
            }
        )
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request carrying X-Session-ID but no X-Branch-ID was captured."
    )
    assert _session_row(db_url, ignored_session) is None


@requires_participation
def test_header_contract_captures_request_and_session(cleanup, db_url):
    """A header carrying branch, stage and project yields one event and one rollup."""
    branch_id = _sentinel("capture")
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_contract_headers(branch_id, TEST_STAGE)),
        branch_id,
    )
    assert "spend_logs_metadata" not in kwargs["standard_logging_object"]["metadata"]
    assert "spend_logs_metadata" not in kwargs["litellm_params"]["metadata"]
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    event = _event_for_request(db_url, response.id)
    assert event is not None, "Header-bearing request was not written to request_events."
    assert event[0] == branch_id
    assert event[1] == TEST_PROJECT
    assert event[2] == TEST_STAGE
    assert event[3] == "direct_callback"
    assert event[4] == "gemini"
    assert event[5] == 9
    assert event[6] == "stop"

    session = _session_row(db_url, branch_id)
    assert session is not None, "Research session was not auto-bootstrapped."
    assert session[0] == TEST_PROJECT
    assert session[1] == TEST_STAGE
    assert session[2] == 1
    assert session[3] == 9

    # Replaying the same LiteLLM call must neither duplicate the event nor inflate
    # the rollup, because the session increment is guarded by the request_id upsert.
    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)
    replayed = _session_row(db_url, branch_id)
    assert replayed[2] == 1, "Replayed callback inflated the session rollup."


@requires_participation
def test_missing_header_writes_nothing(cleanup, db_url):
    """No contract headers present switches telemetry off: nothing may be stored."""
    kwargs = cleanup(_proxy_kwargs())
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request carrying no contract headers was captured."
    )


@requires_participation
def test_stage_header_without_branch_header_writes_nothing(cleanup, db_url):
    """A stage header alone is not enough; the branch header must be present too."""
    kwargs = cleanup(_proxy_kwargs(request_headers={"X-Research-Stage": TEST_STAGE}))
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request carrying only X-Research-Stage was captured."
    )


@requires_participation
def test_branch_and_stage_headers_without_project_writes_nothing(cleanup, db_url):
    """Branch and stage alone must fail Barrier 1; project is never defaulted."""
    branch_id = _sentinel("noproject")
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_contract_headers(branch_id, TEST_STAGE, project=None)),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request with branch and stage but no project was captured. Project must be "
        "declared explicitly, never defaulted."
    )


@requires_participation
def test_branch_id_without_stage_writes_nothing(cleanup, db_url):
    """A branch header alone is not enough; the stage header must be present too."""
    branch_id = _sentinel("nostage")
    kwargs = cleanup(
        _proxy_kwargs(request_headers={"X-Branch-ID": branch_id, "X-Project": TEST_PROJECT}),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request carrying X-Branch-ID but no X-Research-Stage was captured."
    )


@requires_participation
def test_stage_outside_whitelist_writes_nothing(cleanup, db_url):
    """A stage outside VALID_RESEARCH_STAGES must be rejected."""
    branch_id = _sentinel("badstage")
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_contract_headers(branch_id, "not-a-research-stage")),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request carrying an unrecognised refactoring_stage was captured."
    )


@requires_participation
def test_non_participating_project_writes_nothing(cleanup, db_url):
    """A project outside PARTICIPATING_PROJECTS must be rejected before anything else."""
    assert OUTSIDER_PROJECT not in settings.participating_projects
    branch_id = _sentinel("outsider")
    kwargs = cleanup(
        _proxy_kwargs(
            request_headers=_contract_headers(branch_id, TEST_STAGE, project=OUTSIDER_PROJECT)
        ),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    assert _event_for_request(db_url, response.id) is None, (
        "Request from a non-participating project was captured."
    )


@requires_participation
def test_newly_whitelisted_project_captures(cleanup, db_url, monkeypatch):
    """Adding a project to PARTICIPATING_PROJECTS enables telemetry for it."""
    project = "this_pretty_website"
    assert project not in settings.participating_projects
    monkeypatch.setattr(
        settings, "participating_projects", [*settings.participating_projects, project]
    )
    branch_id = _sentinel("newproject")
    kwargs = cleanup(
        _proxy_kwargs(request_headers=_contract_headers(branch_id, TEST_STAGE, project=project)),
        branch_id,
    )
    response = _response_obj()
    start_time, end_time = _one_second_window()

    CoherentHubLogger().log_success_event(kwargs, response, start_time, end_time)

    event = _event_for_request(db_url, response.id)
    assert event is not None, "Newly whitelisted project was not captured."
    assert event[1] == project

    session = _session_row(db_url, branch_id)
    assert session is not None
    assert session[0] == project

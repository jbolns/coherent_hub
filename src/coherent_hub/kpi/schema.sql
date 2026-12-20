CREATE SCHEMA IF NOT EXISTS ai_research;

SET
    search_path TO ai_research,
    public;

-- 1. PER-REQUEST AMBIENT EVENTS (Synced automatically from LiteLLM spend logs)
CREATE TABLE IF NOT EXISTS ai_research.request_events (
    event_id SERIAL PRIMARY KEY,
    request_id TEXT,
    source TEXT NOT NULL DEFAULT 'gateway_sync',
    session_id VARCHAR(255) NOT NULL,
    project VARCHAR(255) NOT NULL,
    refactoring_stage VARCHAR(100) NOT NULL DEFAULT 'baseline',
    provider VARCHAR(50),
    model VARCHAR(100),
    model_version VARCHAR(100),
    finish_reason VARCHAR(50),
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens INTEGER DEFAULT 0,
    cache_read_tokens INTEGER DEFAULT 0,
    cache_write_tokens INTEGER DEFAULT 0,
    cost_usd NUMERIC(10, 6) DEFAULT 0.0,
    latency_ms INTEGER,
    ttft_ms INTEGER,
    tool_calls_count INTEGER DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS request_events_request_id_key
    ON ai_research.request_events (request_id);

CREATE INDEX IF NOT EXISTS request_events_created_at_idx
    ON ai_research.request_events (created_at);

CREATE INDEX IF NOT EXISTS request_events_session_idx
    ON ai_research.request_events (session_id);

CREATE INDEX IF NOT EXISTS request_events_project_idx
    ON ai_research.request_events (project);

CREATE INDEX IF NOT EXISTS request_events_stage_idx
    ON ai_research.request_events (refactoring_stage);

-- 2. AUTOMATED SESSION ROLLUPS (Cumulative task-level aggregate)
CREATE TABLE
    IF NOT EXISTS ai_research.research_sessions (
        session_id text PRIMARY KEY,
        project text,
        refactoring_stage text NOT NULL DEFAULT 'baseline',
        -- Cumulative human dissonance metrics across *all* commits in this session
        lines_added_by_human integer DEFAULT 0,
        lines_deleted_by_human integer DEFAULT 0,
        commit_count integer DEFAULT 0, -- How many commits were part of this task session
        -- Automatically calculated usage metrics
        first_seen timestamptz NOT NULL DEFAULT now (),
        last_seen timestamptz NOT NULL DEFAULT now (),
        total_requests integer NOT NULL DEFAULT 0,
        total_tokens bigint NOT NULL DEFAULT 0,
        total_cost_usd double precision NOT NULL DEFAULT 0
    );

CREATE INDEX IF NOT EXISTS research_sessions_project_idx ON ai_research.research_sessions (project);

-- 3. REPOSITORY GIT ACTIVITY (Passively extracted and categorized by reconcile)
CREATE TABLE IF NOT EXISTS ai_research.repo_commits (
    project text NOT NULL,
    stage text NOT NULL,
    branch text NOT NULL,
    commit_hash text PRIMARY KEY,
    committed_at timestamptz,
    is_agent boolean NOT NULL DEFAULT false,
    lines_added integer NOT NULL DEFAULT 0,
    lines_deleted integer NOT NULL DEFAULT 0,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS repo_commits_project_idx ON ai_research.repo_commits (project);

CREATE INDEX IF NOT EXISTS repo_commits_stage_idx ON ai_research.repo_commits (stage);

-- 4. WATERMARKS FOR IDEMPOTENT INCREMENTAL SYNC (Internal hub state)
CREATE TABLE IF NOT EXISTS ai_research.sync_state (
    key text PRIMARY KEY,
    value jsonb NOT NULL
);

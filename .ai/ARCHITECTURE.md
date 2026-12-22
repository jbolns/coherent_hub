# Architecture

## Description
`coherent_hub` runs as a localized Docker Compose stack. It routes LLM requests from diverse clients through a single unified gateway while persisting opt-in research telemetry in service of insights into human-AI alignment as described in `.ai/PROJECT.md`.

## Infrastructure
### Workflow
```
                ┌─────────────────────────────────────────┐
                │ Client (OpenCode / Aider / Open WebUI)  │
                └────────────────────┬────────────────────┘
                                     │ HTTP (Port 4000)
                                     v
┌──────────────────────────────────────────────────────────────────────────────────┐
│ Docker Stack (ollama-hub network)                                                │
│                                                                                  │
│  ┌──────────────────────┐  In-process   ┌─────────────────────────────────────┐  │
│  │ LiteLLM Proxy        │──────────────>│ src/coherent_hub/telemetry.py       │  │
│  │ (Port 4000)          │  Logger       │ (CoherentHubLogger)                 │  │
│  └──────────┬───────────┘               └──────────────────┬──────────────────┘  │
│             │                                              │                     │
│    ┌────────┴─────────┐                                    │ Direct DB           │
│    │                  │                                    │ Writes              │
│    v                  v                                    v                     │
│ ┌──────────────┐   ┌─────────────────┐                  ┌──────────────────────┐ │
│ │ Ollama       │   │ Cloud Providers │                  │ PostgreSQL           │ │
│ │ (Port 11434) │   │ (Gemini, etc.)  │                  │ (Port 5432)          │ │
│ └──────────────┘   └─────────────────┘                  │ - LiteLLM tables     │ │
│                                                         │ - ai_research schema │ │
│                                                         └──────────────────────┘ │
└──────────────────────────────────────────────────────────────────────────────────┘
```

### Stack Components

| Service | Container Port | Purpose |
| :--- | :--- | :--- |
| **Ollama** | `11434` | Local model execution (GPU-accelerated). |
| **LiteLLM Proxy** | `4000` | Gateway & router exposing an OpenAI-compatible API. |
| **PostgreSQL** | `5432` | Database housing LiteLLM proxy state and the `ai_research` KPI schema. |
| **Open WebUI** | `3000` | Web chat interface for manual testing and prompt interaction. |

## Routing & Model Fallbacks
* **Source of Truth:** All model declarations, aliases, context windows, and fallback chains are defined **exclusively** in `litellm_config.yaml`.
* **Agent Rule on Configuration:** Agents must **never** modify fallback chains, create arbitrary fallback routes, or hardcode model fallback logic in Python code or prompt directives. Any adjustment to model fallbacks belongs in `litellm_config.yaml`.

## Telemetry & KPI Pipeline
Telemetry capture is **completely out-of-band** (zero overhead on the proxy request/response hot path) and **opt-in per request**.

```
Request Header Check -> Whitelist Check -> Valid Stage Check -> Log to DB
│                     │                     │                │
├── Missing ──────────┼── Missing ──────────┼── Invalid ─────┴── Drop
```

### Opt-In Header Contract
A request is ingested into the `ai_research` database **only** if it satisfies all three barrier checks:
1. **Mandatory Headers Present:** The incoming request must carry all three contract HTTP headers: `X-Project`, `X-Research-Stage`, and `X-Branch-ID` (the manually maintained branch/task slug — the ONLY branch identity). They are the sole on/off switch for the direct callback: there is no fallback to any other identifier, metadata alias, or `spend_logs_metadata`. Conversation-level ids the gateway chains from vendor `x-*-session-id` headers (and any plain `X-Session-ID`) are ignored by telemetry; a request without `X-Branch-ID` is dropped at Barrier 2. Stage comes exclusively from `X-Research-Stage`; it is never inferred from branch names or commits. Schema-level stage defaults do not exist (`refactoring_stage` has no DB default). The JSON form `x-litellm-spend-logs-metadata: {"branch_id": "...", "refactoring_stage": "...", "project": "..."}` is consumed only by offline gateway sync, because LiteLLM SpendLogs do not persist ordinary `X-*` headers; it cannot activate the direct callback or override the contract headers.
2. **Project Whitelist:** The target `X-Project` must exist in `PARTICIPATING_PROJECTS` (loaded from `.env`, defaulting to `["coherent_hub"]`). There is no default project *attribution*: a missing `X-Project` still drops telemetry, and an `X-Project` naming an unlisted project is rejected as well.
3. **Valid Stage:** `X-Research-Stage` must match a configured stage in `VALID_RESEARCH_STAGES`.

### Client Header Delivery (vendor-neutral; example: repo-level `opencode.json`)
The hub is vendor-neutral: any OpenAI-compatible client that can attach custom request headers can drive telemetry. This repository's own client is OpenCode. Its entire local delivery setup is gitignored (client-specific, per-user — the public repo ships nothing vendor-bound): a repo-level `opencode.json` that is purely structural, plus one `.md` file per header value in `.opencode/`, wired via `{file:...}` substitution (verified 2026-12-21). Header changes never touch JSON, and automation scripts (ROADMAP item 10) only rewrite small text files.

```json
{
  "$schema": "https://opencode.ai/config.json",
  "providers": {
    "litellm": {
      "headers": {
        "X-Project": "{file:.opencode/project.md}",
        "X-Research-Stage": "{file:.opencode/research-stage.md}",
        "X-Branch-ID": "{file:.opencode/branch-id.md}"
      }
    }
  }
}
```

* **`.opencode/project.md`** — the `X-Project` value (`coherent_hub`).
* **`.opencode/research-stage.md`** — the `X-Research-Stage` value; edit per research phase.
* **`.opencode/branch-id.md`** (per-task) — the `X-Branch-ID` slug, by convention the current branch name at task start: `printf '%s' "$(git branch --show-current)" > .opencode/branch-id.md`. Clients send no branch information of their own (verified for OpenCode: no branch in any request header, request body field, or local session store), so this file is the manual process; ROADMAP item 10 tracks automating it. Telemetry reads `x-branch-id` as the sole branch identity, so `research_sessions.branch_id` holds the branch slug and joins directly against `repo_commits.branch_id`.
* **Deep merge:** OpenCode merges project config over global `~/.config/opencode/opencode.jsonc`; non-conflicting keys are preserved, so global `providers.litellm.settings` (`baseURL`, `apiKey`) and repo-local `headers` both apply — auth and telemetry headers are sent together. Config and file changes apply live (no service restart needed).
* **No fallback:** if any of the three files is missing or blank, requests are dropped at the barriers — telemetry is off, exactly as if the headers were absent. A fresh clone therefore sends no telemetry until the user recreates the local setup (intended off-by-default behavior). Clients' native conversation-level headers (e.g. `x-<vendor>-session-id`) never substitute for the branch slug.

### Active Ingestion Engines
1. **Direct Proxy Callback (`CoherentHubLogger`):**
   * Registered in `litellm_config.yaml` as an in-process callback (`coherent_hub.telemetry.coherent_hub_logger`).
   * Runs inside the proxy container on request completion, capturing latency, token counts (including cache hits), model pricing/costs, tool call counts, and finish reasons directly into `ai_research.request_events` and rolling up `ai_research.research_sessions`.
2. **Git Reconciliation (`coherent-hub reconcile`):**
   * Scans repository commit history, flags agent commits (via prefix matching), and stores commit sizes (`numstat`) keyed by `(project, branch_id, commit_hash)`. An optional `--project` override avoids relying on the repository directory name.
   * **Branch-by-Branch Requirement:** Reconciliation must be run explicitly on each active branch before task completion or branch pruning (see [GUIDELINES.md](../GUIDELINES.md)). Because git commits do not store branch origin pointers and unmerged experimental branches will never hit `main`, branch-by-branch local reconciliation is the sole mechanism ensuring parallel/discarded task branches are captured.
   * Does not store a stage on commits or infer one from branch names; join `repo_commits` to `research_sessions` on `(project, branch_id)` to obtain the header-supplied stage.

*(Note: Gateway spend-log offline sync exists via the CLI (`sync-spend-logs`) but is currently inoperable. It is a second-class enrichment channel only: LiteLLM spend logs persist contract metadata supplied via `spend_logs_metadata`, not ordinary `X-*` headers, and spend-log data never takes precedence over header-derived rows. See `.ai/ROADMAP.md` item 3).*

## Database Storage (configured research schema, default `ai_research`)
PostgreSQL holds the research schema alongside LiteLLM operational tables:
* `request_events`: Raw log of each individual LLM request (`request_id NOT NULL` uniquely identifies an event; `event_id` is the surrogate primary key). The direct callback resolves `request_id` in the same order LiteLLM uses for `LiteLLM_SpendLogs` (response id, then standard logging object id, then `litellm_call_id`) so the unique constraint de-duplicates direct and gateway-synced rows.
* `research_sessions`: Aggregated statistics keyed by `(project, branch_id)` (primary key) — `branch_id` is the `X-Branch-ID` slug, so one row spans one branch lifecycle and joins against `repo_commits.branch_id`.
* `repo_commits`: Git commit metrics keyed by `(project, branch_id, commit_hash)` (primary key) so the same commit can retain per-branch attribution. No stage column is stored; stage comes from the joined session.
* `sync_state`: High-water mark state tracker.

Schema initialization and migrations are fully idempotent and executed via CLI: `uv run coherent-hub init-db`. Migrations converge existing schemas to the fresh `schema.sql` shape, including composite primary keys, `NOT NULL` constraints, and removal of legacy stage defaults.

## Operational & Container Quirks
* **Bind-Mount Bytecode Trap:** `./src/coherent_hub` is mounted read-only (`:ro`) inside the `litellm` container. Standard code changes to Python telemetry logic require a container restart: 
  ```bash
  docker compose restart litellm
  ```
* **Environment Variable Resolution Trap:** `docker compose` evaluates `.env` key-value pairs only when containers are created. If you modify `.env` (such as editing PARTICIPATING_PROJECTS), a simple restart will not load the changes. You must force container recreation:
  ```bash
  docker compose up -d --force-recreate litellm
  ```
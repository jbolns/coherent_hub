# Architecture

## Description
`coherent_hub` runs as a localized Docker Compose stack. It routes LLM requests from diverse clients through a single unified gateway while persisting opt-in research telemetry.

## Infrastructure
### Workflow
```
                ┌─────────────────────────────────────────┐
                │ Client (Cline / Aider / Open WebUI)     │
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
1. **Mandatory Headers Present:** The incoming request must carry all three metadata fields:
   * **Via custom HTTP headers:** `X-Project`, `X-Research-Stage`, and `X-Session-ID`.
   * **Via JSON metadata (scripts/probes):** `x-litellm-spend-logs-metadata: {"session_id": "...", "refactoring_stage": "...", "project": "..."}`
2. **Project Whitelist:** The target `X-Project` must exist in `PARTICIPATING_PROJECTS` (loaded from `.env`). There is no default project fallback; unlisted or missing projects drop telemetry cleanly.
3. **Valid Stage:** `X-Research-Stage` must match a configured stage in `VALID_RESEARCH_STAGES`.

### Active Ingestion Engines
1. **Direct Proxy Callback (`CoherentHubLogger`):**
   * Registered in `litellm_config.yaml` as an in-process callback (`coherent_hub.telemetry.coherent_hub_logger`).
   * Runs inside the proxy container on request completion, capturing latency, token counts (including cache hits), model pricing/costs, tool call counts, and finish reasons directly into `ai_research.request_events` and rolling up `ai_research.research_sessions`.
2. **Git Reconciliation (`coherent-hub reconcile`):**
   * Scans repository commit history, flags agent commits (via prefix matching), and correlates commit sizes (`numstat`) with session telemetry.

*(Note: Gateway spend-log offline sync is disabled. See `.ai/ROADMAP.md` items 6–7).*

## Database Storage (`ai_research` Schema)
PostgreSQL holds the `ai_research` schema alongside LiteLLM operational tables:
* `request_events`: Raw log of each individual LLM request (`request_id` primary key).
* `research_sessions`: Aggregated statistics rolled up strictly by `session_id`.
* `repo_commits`: Git commit metrics linked by `commit_hash`.
* `sync_state`: High-water mark state tracker.

Schema initialization and migrations are fully idempotent and executed via CLI: `uv run coherent-hub init-db`.

## Operational & Container Quirks
* **Bind-Mount Bytecode Trap:** `./src/coherent_hub` is mounted read-only (`:ro`) inside the `litellm` container. Standard code changes to Python telemetry logic require a container restart: 
  ```bash
  docker compose restart litellm
  ```
* **Environment Variable Resolution Trap:** `docker compose` evaluates `.env` key-value pairs only when containers are created. If you modify `.env` (such as editing PARTICIPATING_PROJECTS), a simple restart will not load the changes. You must force container recreation:
  ```bash
  docker compose up -d --force-recreate litellm
  ```
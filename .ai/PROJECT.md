# Project context

## Description
A research-oriented LLM hub unifying cloud and local models behind a single OpenAI-compatible endpoint (LiteLLM proxy on localhost:4000). Built to log key performance indicators and support empirical study of the researcher's evolving interaction with LLM agents.

### Long-term goal
Systematic KPI capture — per-model/agent performance, latency, cost, fallback/reliability events, routing and delegation patterns — persisted for longitudinal analysis, giving the researcher insight into how their relation with the agents evolves. Hybrid cloud+local mixing is considered valuable infrastructure, but not the headline goal itself. NOT built yet.

### Current scope
Robust access point to cloud models + task delegation to other cloud models. Local models exist but are assistive-only (weak tool-calling integration). KPI capture is implemented for requests that opt in via the applicable headers (see below). Gateway spend-log sync exists but is inoperable — see `ROADMAP.md`. Analysis and reporting on the captured measurements are not built — see `ROADMAP.md`.

## Workspace Constraints & Rules
- **No Artifact Folders:** Do NOT create `build/`, `dist/`, `out/`, or any static bundling/compilation artifact folders. 
- **Direct Execution:** Keep the workspace flat, minimal, and run/test code directly from source using native interpreters (`python`, `pytest`).
- **Early Stage Prototyping:** Favor clean, direct code over heavy abstraction or premature framework scaffolding.

## Architecture & Code Map
- **Gateway & Routing:** LiteLLM proxy (`localhost:4000`) configured via `litellm_config.yaml`.
- **Infrastructure Stack:** Docker Compose (`docker-compose.yml`) running Ollama (`:11434`), PostgreSQL (`:5432`), LiteLLM (`:4000`), and Open WebUI (`:3000`).
- **Core Package (`src/coherent_hub/`):**
  - `config.py` & `telemetry.py`: LiteLLM custom logging callback for KPI capture.
  - `reconcile.py`: Git history and diff reconciliation.
  - `kpi/`: Database schema bootstrap (`schema.sql`), metrics sync, and storage.
  - `main.py`: CLI command interface (`init-db`, `reconcile`).

## Research Telemetry & KPI Capture
- **Opt-in Only:** Telemetry records requests *only* when explicit client headers are passed:
  - `X-Project`
  - `X-Research-Stage`
  - `X-Branch-ID` (the ONLY branch identity: the manually maintained branch/task slug)
- All three fields are mandatory. Omitting any of them completely disables tracking for that request. There are **no fallbacks**: conversation-level session ids chained by the gateway (or a plain `X-Session-ID`) are ignored, so sessions aggregate strictly per branch lifecycle. Stage is always header-supplied and never inferred from branch names.
- Repositories must match the `PARTICIPATING_PROJECTS` allow-list (defined in `.env`, defaulting to `["coherent_hub"]`); a header naming an unlisted project is rejected rather than attributed elsewhere.

## Secrets & Configuration Notes
- Stored in `.env` (never commit or expose).
- `LITELLM_API_KEY` serves as the local **LiteLLM gateway master key** (bearer token), *not* an upstream OpenAI provider key. It matches OpenCode's native LiteLLM provider environment variables alongside `LITELLM_BASE_URL`. Upstream OpenAI calls use `OPENAI_PRIVATE_API_KEY`.
- **Header delivery is client-agnostic:** any OpenAI-compatible client that can attach custom request headers works. This repository's own client is OpenCode, whose entire delivery setup is local and gitignored (the public repo ships nothing vendor-bound): global `~/.config/opencode/opencode.jsonc` holds the hub provider credentials (`providers.litellm.settings`: `baseURL` + `apiKey`); a repo-level `opencode.json` adds only `providers.litellm.headers`, each value sourced via `{file:...}` from its own file in `.opencode/` (`project.md`, `research-stage.md`, `branch-id.md`). Future automation only rewrites the small `.md` files. Full snippet and verified behavior: `.ai/ARCHITECTURE.md` § Client Header Delivery.

## Source of Truth & Documentation Protocol
- The `.ai/` directory is the single source of truth for architecture and specs (`ARCHITECTURE.md`, `ROADMAP.md`).
- Read relevant `.ai/` files before starting non-trivial tasks to avoid full-repository context sweeps.
- If your code changes system behavior or architecture, update the corresponding `.ai/` documentation.

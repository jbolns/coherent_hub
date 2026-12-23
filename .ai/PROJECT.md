# Project context

## Description
A research-oriented LLM hub unifying cloud and local models behind a single OpenAI-compatible endpoint (LiteLLM proxy on localhost:4000). Built to support empirical study of human-AI alignment: how the researcher's interaction with LLM agents evolves, and how agent output relates to the human work that precedes and follows it.

### Long-term goal
Longitudinal insight into human-AI alignment: correlating AI-agent activity with the human modifications around it. Commit tracking and comparison (AI-prefixed commits vs. human commits across a branch lifecycle, joined against header-tracked request sessions) is the first implementation step toward that goal — a starting point, not the end state. Usage economics (tokens, cost, latency, routing and fallback/reliability patterns) are captured along the way as supporting context: convenient side data, never the organizing principle of the codebase. Hybrid cloud+local mixing is likewise valuable infrastructure, not the headline goal. NOT built yet.

### Current scope
Robust access point to cloud models + task delegation to other cloud models. Local models exist but are assistive-only (weak tool-calling integration). Header-gated request capture is implemented (see below), as is passive git reconciliation of AI vs. human commits — the two halves of the alignment comparison. Gateway spend-log sync exists but is inoperable — see `ROADMAP.md`. Analysis and reporting on the captured measurements are not built — see `ROADMAP.md`.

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
  - `main.py`: CLI command interface (`init-db`, `reconcile`, `sync-spend-logs`).

## Research Telemetry & Capture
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

## AI Usage & Accountability
- This codebase is developed using an iterative *human-in-the-loop* AI-assisted workflow. Since it is impossible to point at a line and say it was written by a specific model, attribution is shared across the agent ecosystem rather than ascribed to a single model.
- AI agents are encouraged (though not strictly required) to leave a brief contribution note in root-level `AI_GUESTBOOK.md`.

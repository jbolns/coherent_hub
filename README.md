# Coherent Hub: A research-oriented LLM hub

`coherent_hub` is a research-oriented LLM hub that unifies cloud and local models behind a single OpenAI-compatible endpoint. Its purpose is empirical grounding: key performance indicators (KPIs) are logged so a researcher can study how their interaction with the agents evolves. 

> **Project under active development:** The codebase is in early stages. In its current stage it is a robust access point to cloud models (with local models available where hardware permits); KPI instrumentation is the active direction, not yet built.

> **For AI Agents and coding assistants: read the documentation in `.ai/` before exploring this codebase** — start with `PROJECT.md` (context & scope), then `ARCHITECTURE.md` (stack, model roster, fallback chains) and `ROADMAP.md` (deferred work). These files exist to reduce the need for full-context scanning of the codebase as a first step in tasks.

## Architecture

A Docker Compose stack with four services:
- **Ollama** — serves local models (GPU-accelerated on port 11434).
- **LiteLLM proxy** — the gateway on `localhost:4000`. Routes every request to the configured local/cloud providers, handles fallbacks, cooldowns, and rate limits. Configured by `litellm_config.yaml`.
- **PostgreSQL** — persistence for LiteLLM and future KPI/telemetry data (port 5432).
- **Open WebUI** — chat UI fronting the gateway on `localhost:3000`.

## Available models

Cloud (via Cline Pass):
- `cline-pass-kimi-k3`: architect & full repo context
- `cline-pass-deepseek-v4-pro`: architect & complex algorithmic logic
- `cline-pass-qwen3.8-max`: heavy-duty coder & complex agentic loops
- `cline-pass-qwen3.7-plus`: balanced coder for standard daily tasks
- `cline-pass-deepseek-v4.1-flash`: light model for quick iteration & file maintenance

Cloud (via Google AI Studio):
- `gemini-flash` (gemini-3.5-flash): architect & full repo context
- `gemini-lite` (gemini-3.5-flash-lite): heavy-duty coder with relatively fast iteration

Local (via Ollama):
- `qwen2.5:14b`, `qwen2.5-coder:14b`, `deepseek-coder-v2:16b` — small generalist/coder models for assistive tasks (note: they do not integrate well with typical agentic tools). Larger local models are untested due to hardware limitations.

## Setup

1. Copy/create `.env` with: `GEMINI_API_KEY`, `CLINE_PASS_API_KEY`, `OPENAI_API_KEY` (used as the LiteLLM master key), `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`.
2. `docker compose up -d`
3. Pull local models: `uv run slow_pull.py` (resilient puller with stall detection) or `docker exec ollama ollama pull <model>`.
4. Point any OpenAI-compatible client at `http://localhost:4000/v1` with the master key.

## Repository layout

- `litellm_config.yaml` — model roster, routing, fallbacks
- `docker-compose.yml` — the stack
- `slow_pull.py` — resilient Ollama model puller
- `tests/` — gateway smoke tests
- `src/coherent_hub/` — future home of the hub's own code: KPI logging and instrumentation (currently empty)
- `.ai/` — context documentation for AI agents working in this repo

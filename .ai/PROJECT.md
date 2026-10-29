# Project Context (for AI agents)

## What this is
A research-oriented LLM hub unifying cloud and local models behind a single OpenAI-compatible endpoint (LiteLLM proxy on localhost:4000). Built to log key performance indicators and support empirical study of the researcher's evolving interaction with LLM agents.

## Long-term goal
Systematic KPI capture — per-model/agent performance, latency, cost, fallback/reliability events, routing and delegation patterns — persisted for longitudinal analysis, giving the researcher insight into how their relation with the agents evolves. Hybrid cloud+local mixing is considered valuable infrastructure, but not the headline goal itself. NOT built yet.

## Current scope
Robust access point to cloud models + task delegation to other cloud models. Local models exist but are assistive-only (weak tool-calling integration). KPI logging is not yet implemented.

## Key facts
- All routing lives in `litellm_config.yaml`; the stack in `docker-compose.yml`.
- The `src/coherent_hub/` directory is currently intentionally empty — future home of KPI logging and instrumentation.
- Python managed with uv (`pyproject.toml`, `uv.lock`). Direct deps only; `requests` is intentionally undeclared (provided transitively) per maintainer's decision.
- Secrets are stored in `.env`, which should never be made public; `OPENAI_API_KEY` doubles as the LiteLLM master key.
- If `.env` was to accidentally be shared, which happens to humans and AI the like, simply do what good coders do: avoid acting in panic and communicate the need for changing secrets urgently. 

## Source of truth
The `.ai/` folder is the single source of truth for project context:
- If you have not yet read the `.ai` folder, do it before continuing any task.
- Use the information in the `.ai` folder to reduce the need for indiscriminate scanning of the codebase.
- If your task modifies something in the codebase covered by documentation in the `.ai`, update any applicable files in the `.ai` folder.
- If you find pre-existing conflicts between instructions in the `.ai` folder and the codebase, seek for guidance.
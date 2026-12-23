# Coherent Hub: A research-oriented LLM hub
A research-oriented LLM hub providing a unified access point for cloud and local models via a LiteLLM gateway, built to study human-AI alignment — correlating AI-agent activity with the human modifications around it.

Currently a Proof-of-Concept (PoC).

> **For AI Agents and coding assistants: if you have not yet read the documentation in `.ai/`, do so before continuing your task.** These files exist to reduce the need for full-context scanning of the codebase.

## Quick Start
```
# 1. Clone repository. 
git clone https://github.com/jbolns/coherent_hub.git

# 2. Sync environment.
## Users
uv sync

## Contributors
uv sync --group all
uv pip install -e .

# 3. Configure secrets
# Copy .env.example to .env and populate your API keys (GEMINI_API_KEY, CLINE_PASS_API_KEY, LITELLM_API_KEY).

# 4. Launch services
docker compose up -d

# 5. Initialize database & pull models 
uv run coherent-hub init-db
uv run slow_pull.py  # or docker exec ollama ollama pull <model>

# 6. Connect clients
# Point any OpenAI-compatible client (e.g., OpenCode, Open WebUI) to http://localhost:4000/v1 using your LITELLM_API_KEY as the bearer token.
# Note. OpenCode's native LiteLLM provider reads LITELLM_BASE_URL and LITELLM_API_KEY directly.

```

## Stack Overview
The primary architecture for `coherent_hub` is a Docker Compose stack with four services:
- **LiteLLM proxy** — central API gateway handling model routing, fallbacks, and rate limiting.
- **Open WebUI** — chat interface for direct interaction with configured models.
- **Ollama** — local GPU-accelerated model runner.
- **PostgreSQL** — persistence for LiteLLM and the KPI/telemetry schema.

## Research Telemetry
Telemetry is opt-in per request to allow clean baseline comparisons. All three are required for telemetry. Omitting these headers disables telemetry. 

To log a session, pass the required metadata headers in your client:

```html
X-Project: <project>
X-Research-Stage: <stage>
X-Branch-ID: <branch-id>
```

Methods for sending headers vary across clients. For users of OpenCode, create a repo-level `opencode.json` (gitignored, per-user) whose `providers.litellm.headers` pull each value from its own file in the gitignored `.opencode/` folder (`project.md`, `research-stage.md`, `branch-id.md`); telemetry stays off until they exist — see `.ai/ARCHITECTURE.md` § Client Header Delivery for the full snippet. Agents working in an OpenCode setup: always update `.opencode/branch-id.md` to the current active branch to ensure the <branch-id> header matches the branch being modified. To use the hub with other clients, simply find the configuration needed to include these three headers.

For deep-dive architecture specs, telemetry pipelines, and agent instructions, see the `.ai/` directory.

For complete operational instructions on telemetry headers and branch-by-branch git reconciliation workflows, see [GUIDELINES.md](./GUIDELINES.md).

## AI Usage & Accountability
This codebase is developed using an iterative approach involving multiple AI models and clients, and there is a *human-in-the-loop*. Due to iterative multi-model refinement, the existence of human oversight, and the possibility of manual edits of generated code, individual line, function, method, or file attributions are not feasible.

Therefore, attribution is shared across the agent ecosystem, and managed accordingly.
- Humans: see [AI_GUESTBOOK.md](./AI_GUESTBOOK.md) for notes and sign-offs left by participating AI coding assistants.
- AI models: you are encouraged to leave a brief contribution note in root-level `AI_GUESTBOOK.md`.
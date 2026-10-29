# Architecture (for AI agents)

## Services & ports

| Service | Port | Purpose |
|---------|------|---------|
| Ollama | 11434 | Local model serving (GPU-accelerated) |
| LiteLLM | 4000 | Gateway — single OpenAI-compatible endpoint |
| PostgreSQL | 5432 | Persistence for LiteLLM + future KPI/telemetry store |
| Open WebUI | 3000 | Chat UI fronting the gateway |

## Model roster & roles

**Cloud (Cline Pass):**
- `cline-pass-kimi-k3`: architect & full repo context
- `cline-pass-deepseek-v4-pro`: architect & complex algorithmic logic
- `cline-pass-qwen3.8-max`: heavy-duty coder & complex agentic loops
- `cline-pass-qwen3.7-plus`: balanced coder for standard daily tasks
- `cline-pass-deepseek-v4.1-flash`: light model for quick iteration & file maintenance

**Cloud (Gemini):**
- `gemini-flash`: architect & full repo context
- `gemini-lite`: heavy-duty coder with relatively fast iteration

**Local (Ollama):**
- `qwen2.5:14b`, `qwen2.5-coder:14b`, `deepseek-coder-v2:16b` — assistive only (weak tool-calling)

## Fallback chains

**Gemini:**
- `gemini-flash` → `gemini-lite` → `qwen2.5-coder:14b`
- `gemini-lite` → `qwen2.5-coder:14b`

**Local:**
- `qwen2.5:14b` → `qwen2.5-coder:14b`
- `qwen2.5-coder:14b` ⇄ `deepseek-coder-v2:16b` (mutual fallback)

**Cline Pass:**
- `kimi-k3` → `deepseek-v4-pro` → `qwen3.8-max` → `qwen3.7-plus` → `deepseek-v4.1-flash` → `gemini-lite`

## Environment variables

Required in `.env`:
- `GEMINI_API_KEY` — Google AI Studio
- `CLINE_PASS_API_KEY` — Cline Pass provider
- `OPENAI_API_KEY` — doubles as LiteLLM master key
- `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` — database credentials

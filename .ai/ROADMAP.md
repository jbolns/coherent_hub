# Roadmap (for AI agents)

Deferred work items. These are intentionally out of scope for the current session.

## 1. Split test suites
Split `tests/test_gateway.py` into cloud vs. local test suites. Cloud tests need paid/quota awareness; local tests need Ollama running.

## 2. Build out `src/coherent_hub/`
Implement the hub's own code: config module, client wrapper, KPI logging and instrumentation primitives. Currently empty by design.

## 3. Test larger local models
When hardware allows, test larger local models beyond the 14b/16b range.

## 4. Consider declaring `requests` explicitly
If `slow_pull.py` grows, consider adding `requests` to `pyproject.toml` even though it's currently provided transitively.

## 5. Design the KPI schema
Decide which indicators to capture (latency, tokens, cost, fallback events, model/agent identity, session tagging), where they are stored (PostgreSQL), and via which mechanism (e.g., LiteLLM logging callbacks).

## 6. Analysis and export tooling
Provide a way for the researcher to query KPI history and study longitudinal trends (usage patterns, delegation behavior, reliability, cost) over time.

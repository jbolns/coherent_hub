# Roadmap (for AI agents)

Deferred work items. These are intentionally out of scope for the current session.

## 1. Split test suites
Split `tests/test_gateway.py` into cloud vs. local test suites. Cloud tests need paid/quota awareness; local tests need Ollama running.

## 2. Build out `src/coherent_hub/`
Implement the hub's own code: config module, client wrapper, task delegation primitives. Currently empty by design.

## 3. Test larger local models
When hardware allows, test larger local models beyond the 14b/16b range.

## 4. Consider declaring `requests` explicitly
If `slow_pull.py` grows, consider adding `requests` to `pyproject.toml` even though it's currently provided transitively.

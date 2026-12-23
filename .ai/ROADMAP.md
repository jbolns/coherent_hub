# Roadmap
Deferred work items, organized into a disciplined, dependency-driven execution order.

## Phase 1: Quick Wins & Test Hygiene
*Get the test suite green and fix immediate configuration gaps with zero architectural overhead.*

### 1.1. Establish `coherent_hub` as the Uniform Default Project
> **[DONE]** `PARTICIPATING_PROJECTS` now defaults to `["coherent_hub"]` in `Settings`, with no project attribution fallback: telemetry only happens when an explicit `X-Project` header names a project in the allow-list; unlisted or missing projects log nothing. This prevents drift if the researcher forgets to update the allow-list when switching repositories.

### 1.2. Per-token cost for Cline Pass models
LiteLLM has no price map for `openai/cline-pass/*`, so `cost_usd` is `0.000000` on every such row and `total_cost_usd` rollups are meaningless. Fixable with no code by adding `input_cost_per_token` / `output_cost_per_token` to those entries in `litellm_config.yaml`.

Find up-to-date reference costs for Cline Pass models at `https://docs.cline.bot/getting-started/clinepass`.

## Phase 2: Core Data Pipeline Repair
*Fix the broken offline sync pipeline and data structures so both direct callbacks and gateway sync operate on a healthy contract.*

### 2.1. Repair `LiteLLM_SpendLogs` Prisma drift & align gateway sync with the strict-header contract
*(Do items in this subsection together)*
- **Schema Repair:** `public."LiteLLM_SpendLogs"` is missing from the database even though migration tables show applied state. Generate missing DDL (`prisma migrate diff`) and apply it non-destructively. This unblocks `tests/test_sync.py`.
- **Header Alignment:** Ensure the synchronization path enforces the strict-header contract (complete `spend_logs_metadata` only, no project attribution fallback, `PARTICIPATING_PROJECTS` allow-list) while maintaining proper timestamp and watermark type handling.
- **Spend-Log Linkage:** Find a way to sync spend logs to the other research tables while maintaining spend logs as a second-class citizen. Spend-log data must never take precedence over the header-derived contract, but it should be linked/cross-referenced to header-tracked requests where possible. Investigate standard correlation headers available on live requests: OpenCode currently does **not** send `X-Client-Request-Id`, though it does send `traceparent` and `b3`; also evaluate `request_id` matching and whether any client-side or proxy-side header forwarding can supply a stable correlation key.
- **Rollup Authority:** The direct callback increments `research_sessions` incrementally and has no self-repair, while the sync recomputes and overwrites those rollups wholesale. Define which path holds repair authority and how deletions/retention (item 6) propagate, so the second-class path can never silently overwrite first-class state.

### 2.2. Fix known-failing tests
- The items in the previous subsection should unblock `tests/test_sync.py`. Ensure this is the case and get this test online.
- `tests/test_reconciliation.py` now isolates its own project whitelist and narrows cleanup to test-created commit hashes, so it is safe to run alongside live data.
- Tag `tests/test_gateway.py` as optional. Small local models have been downloaded already to test basic functionality. The next relevant usage of the `slow_pull.py` facility will require better hardware, so keep this test optional until then.
- Establish a fully green `pytest` baseline.

### 2.3. Normalize model spelling divergence
The direct callback stores `kwargs["model"]` (`cline-pass/qwen3.8-max`) while the sync path stores `model_group` (`cline-pass-qwen3.8-max`). Per-model KPIs split into two spellings for one route. Normalize this once Phase 2 sync is stabilized. Also normalize `model_version` semantics: the callback stores the provider's response model string (`response_obj.model`), whereas the sync stores LiteLLM's internal route string — same column, two meanings; align both during normalization.

## Phase 3: Schema Enrichment & Research Linkage
*Expand what telemetry captures once the base pipeline is rock solid.*

### 3.1. Refine the KPI schema
Capture reliability events (failures, cooldowns, fallbacks, retries) which are missing from success-only spend logs—requires LiteLLM failure callbacks or `LiteLLM_ErrorLogs`. Add a retention/archival policy for `request_events` and per-agent (not just per-model) identity tracking. Also: align cost column types (`request_events.cost_usd NUMERIC(10,6)` vs `research_sessions.total_cost_usd double precision`); and, if response caching is ever enabled, replicate LiteLLM's `_cache_hit<ts>` request-id suffixing in the direct callback so cache-hit events do not de-duplicate against the original response's row.

### 3.2. Link Git commits to sessions
`repo_commits` links to sessions via `(project, branch_id)`, and commit-level stage is derived from the joined `research_sessions.refactoring_stage`. Human-side lines/commit metrics remain unpopulated; decide how to attribute commits when a branch changes stage mid-life.
- **Branch Identity Source of Truth:** `reconcile` derives `branch_id` from the live git branch at scan time, while sessions use the `X-Branch-ID` slug; the join currently depends on an unenforced naming convention. Decide the canonical identity — slug-first (e.g. via a `--branch-id` flag or reading the target repo's `.opencode/branch-id.md`) or git-first — and whether the slug convention should be validated.
- **Ancestry Attribution:** `repo.iter_commits(rev=<current branch>)` walks the entire reachable history, attributing all ancestor commits to whatever branch is checked out at scan time; after merges the same commit accumulates per-branch rows. Narrow attribution (e.g., branch-point deltas) before human-side lines/commit metrics are populated, or they will count whole-repo history per branch.

### 3.3. Decide the temporal rationale for research events
`request_events.created_at` currently carries source-dependent semantics: the direct callback stores request *end* time, the gateway sync stores request *start* time. The sync's latest-stage selection already orders by this column, and item 11's analysis would build on it further. In addition, Git commit timestamps (`repo_commits.committed_at`) carry author/committer local time zone offsets converted to UTC, which can introduce micro-offsets or ordering skews when correlated against server-side request events across diverse developer/agent workstations.
> **[DECISION REQUIRED]** Before any further timestamp-dependent infrastructure is added, decide whether wall-clock timestamps are the right reconciliation primitive for the alignment study at all, or whether a different rationale (branch/session-scoped sequencing, request-id ordering, correlation through git history) should be canonical. The researcher is hesitant about timestamps pre-determining analytical outcomes; until this is settled, do not extend timestamp usage beyond what exists. If timestamps are kept, first normalize `created_at` to a single convention (request start) across both ingestion engines and account for git timezone drift.

### 3.4. Harden the `reconcile` CLI
- **CWD-independent configuration:** `Settings` resolves `env_file=".env"` relative to the invocation directory. Running `coherent-hub reconcile` from outside the hub repo silently loses the hub's `.env` (allow-list falls back to `["coherent_hub"]` and DB settings to local defaults) or loads a foreign `.env` from the target repository. Resolve configuration deterministically (explicit `--env-file`, a `COHERENT_HUB_ENV` variable, or repo-anchored discovery).
- **Skip visibility:** `reconcile_repo` returns 0 for non-participating projects with no signal, and the CLI prints a success-looking `Reconciled 0 commits.` — emit a clear warning naming the rejected project and the allow-list source instead.

### 3.5. Make the telemetry callback resilient
`CoherentHubLogger` opens a fresh psycopg connection per event, spawns an unbounded `asyncio.to_thread` per request, and swallows every error to stderr. Under burst (e.g. subagent fan-out), raw connections can exhaust Postgres `max_connections`, and every failure silently drops research events — precisely when delegation activity peaks. Add bounded connection reuse (small pool or shared connection) and a retry/dead-letter path, or at minimum a persisted loss counter, so capture completeness is observable rather than assumed.

## Phase 4: Automation & Operationalizing
*Move from manual operator triggers to automated background operations and maintenance.*

### 4.1. Schedule telemetry ingestion
`sync-spend-logs` and `reconcile` are manual CLI calls today. Wire them into a timer, cron job, or a compose sidecar so capture is genuinely ambient rather than operator-triggered.

### 4.2. Split test suites
Split `tests/test_gateway.py` into cloud vs. local test suites. Cloud tests need paid/quota awareness; local tests need Ollama running.

### 4.3. Automate `X-Branch-ID` Extraction (improvement on the existing manual process)
> **[MANDATORY DEFERRED] Do NOT attempt or implement until all prior items (1–9) are 100% completed and baseline stability is established.**
- **Goal:** Research automated ways to populate the `X-Branch-ID` header. The current process is manual: `.opencode/branch-id.md` is a gitignored slug set to the current branch name at task start, sent by `opencode.json` via `{file:...}` substitution. All three contract headers now live as one `.md` file each in `.opencode/`, so automation scripts only ever rewrite small text files — never the JSON config. Automation would make branch-level session attribution zero-friction; until then the manual file remains the source of truth.
- **Research directions:**
  - **Branch-ID automation:** an OpenCode plugin with an `http.request` hook that reads the active branch per request and sets `X-Branch-ID`; or a git `post-checkout` hook that rewrites `.opencode/branch-id.md`; or proxy-side mapping of `x-opencode-project` (directory hash) plus request timestamps against host git state; or upstream OpenCode support for command/git variable substitution in config values. Equivalent hooks in other clients would work the same way — the hub side is vendor-neutral.
  - **Project extraction:** derive the repository name from client workspace metadata or root-folder pathing rather than the committed `X-Project` value.
  - **Stage derivation:** Stage is always supplied explicitly via `X-Research-Stage`; do not infer it from branch names or commits.

### 4.4. Pin base images
`ollama/ollama:latest`, `ghcr.io/berriai/litellm:latest` (base of `docker/litellm.Dockerfile`), and `ghcr.io/open-webui/open-webui:main` float. Combined with the callback's swallowed errors (item 14), a routine rebuild can silently break telemetry via an upstream LiteLLM change — `spend_logs_metadata` has already changed type across LiteLLM versions. Pin to digests or version tags and upgrade deliberately.

### 4.5. Review fallback chains
Config-only task reserved to the researcher (see `ARCHITECTURE.md` § Routing & Model Fallbacks — agents must not modify fallbacks). Known content issues: `qwen2.5-coder:14b ↔ deepseek-coder-v2:16b` form a 2-node cycle, and cloud→local fallbacks (e.g. `gemini-flash → qwen2.5-coder:14b`, `cline-pass-deepseek-v4.1-flash → gemini-lite → …`) drop from ~1M-token contexts to `num_ctx: 16384`, making those fallbacks near-guaranteed failures on long conversations.

## Phase 5: Long-Term Exploration & Value
*Downstream tools and exploratory hardware testing.*

### 5.1. Analysis, Export & Visualization Tooling
- **Goal:** Provide rich quantitative insight into human-AI collaboration dynamics by translating persisted `ai_research` metrics (token velocity, latency, fallback frequency, costs, and Git diff correlations) into visual trends and exportable research reports.
- **Python Visualization Pipeline:**
  - Build CLI/notebook reporting scripts under `src/coherent_hub/analysis/` using `pandas`, `matplotlib`, and `seaborn`.
  - Core charts to generate:
    - **Cost & Token Velocity:** Longitudinal spend and token consumption trends broken down by model/provider.
    - **Delegation & Routing Patterns:** Model distribution stacked bar charts showing proxy routing choices per research stage/task.
    - **Reliability & Latency Profiles:** Distribution plots (boxplots/KDE) of time-to-first-token (TTFT), total latency, and retry/fallback rates across providers.
    - **Human-AI Alignment Alignment:** Scatter and regression plots joining `research_sessions` usage with `repo_commits` diff sizes (lines added/deleted).
- **Export & Dashboard Integration:**
  - Standardized JSON / CSV data exporter CLI command: `uv run coherent-hub export-kpi --format csv --out ./reports/`.
  - Optional web frontend interface (e.g., lightweight Streamlit app, Open WebUI telemetry tab, or Grafana dashboard overlay backed by the Postgres schema) for interactive filtering by project, session, and time window.

### 5.2. Introduce larger local models
When hardware allows, test larger local models beyond the 14b/16b range.
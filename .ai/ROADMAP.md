# Roadmap
Deferred work items, organized into a disciplined, dependency-driven execution order.

## Phase 1: Quick Wins & Test Hygiene
*Get the test suite green and fix immediate configuration gaps with zero architectural overhead.*

### 1. Establish `coherent_hub` as the Uniform Default Project
- **Goal:** Re-introduce `coherent_hub` as a controlled, standardized default project across configuration, direct callbacks, and sync pipelines.
- **Concept:** Rather than dropping unlabelled requests or relying on scattered legacy defaults, cleanly establish `coherent_hub` as the uniform default project. This ensures internal hub development and testing track reliably against the project itself. Nonetheless, ensure telemetry only happens if a project header is explicitly given. The objective of having a default project is simply clarity. No telemetry should ensue without headers.

### 2. Per-token cost for Cline Pass models
LiteLLM has no price map for `openai/cline-pass/*`, so `cost_usd` is `0.000000` on every such row and `total_cost_usd` rollups are meaningless. Fixable with no code by adding `input_cost_per_token` / `output_cost_per_token` to those entries in `litellm_config.yaml`.

Find up-to-date reference costs for Cline Pass models at `https://docs.cline.bot/getting-started/clinepass`.

## Phase 2: Core Data Pipeline Repair
*Fix the broken offline sync pipeline and data structures so both direct callbacks and gateway sync operate on a healthy contract.*

### 3. Repair `LiteLLM_SpendLogs` Prisma drift & align gateway sync with the strict-header contract
*(Do items in this subsection together)*
- **Schema Repair:** `public."LiteLLM_SpendLogs"` is missing from the database even though migration tables show applied state. Generate missing DDL (`prisma migrate diff`) and apply it non-destructively. This unblocks `tests/test_sync.py`.
- **Header Alignment:** Ensure the synchronization path correctly aligns with the uniform default project policy for unlabelled traffic while maintaining proper timestamp and watermark type handling.
- **Spend-Log Linkage:** Find a way to sync spend logs to the other research tables while maintaining spend logs as a second-class citizen. Spend-log data must never take precedence over the header-derived contract, but it should be linked/cross-referenced to header-tracked requests where possible. Investigate standard correlation headers available on live requests: OpenCode currently does **not** send `X-Client-Request-Id`, though it does send `traceparent` and `b3`; also evaluate `request_id` matching and whether any client-side or proxy-side header forwarding can supply a stable correlation key.

### 4. Fix known-failing tests
- The items in the previous subsection should unblock `tests/test_sync.py`. Ensure this is the case and get this test online.
- `tests/test_reconciliation.py` now isolates its own project whitelist and narrows cleanup to test-created commit hashes, so it is safe to run alongside live data.
- Tag `tests/test_gateway.py` as optional. Small local models have been downloaded already to test basic functionality. The next relevant usage of the `slow_pull.py` facility will require better hardware, so keep this test optional until then.
- Establish a fully green `pytest` baseline.

### 5. Normalize model spelling divergence
The direct callback stores `kwargs["model"]` (`cline-pass/qwen3.8-max`) while the sync path stores `model_group` (`cline-pass-qwen3.8-max`). Per-model KPIs split into two spellings for one route. Normalize this once Phase 2 sync is stabilized.

## Phase 3: Schema Enrichment & Research Linkage
*Expand what telemetry captures once the base pipeline is rock solid.*

### 6. Refine the KPI schema
Capture reliability events (failures, cooldowns, fallbacks, retries) which are missing from success-only spend logs—requires LiteLLM failure callbacks or `LiteLLM_ErrorLogs`. Add a retention/archival policy for `request_events` and per-agent (not just per-model) identity tracking.

### 7. Link Git commits to sessions
`repo_commits` links to sessions via `(project, branch_id)`, and commit-level stage is derived from the joined `research_sessions.refactoring_stage`. Human-side lines/commit metrics remain unpopulated; decide how to attribute commits when a branch changes stage mid-life.

## Phase 4: Automation & Operationalizing
*Move from manual operator triggers to automated background operations and maintenance.*

### 8. Schedule telemetry ingestion
`sync-spend-logs` and `reconcile` are manual CLI calls today. Wire them into a timer, cron job, or a compose sidecar so capture is genuinely ambient rather than operator-triggered.

### 9. Split test suites
Split `tests/test_gateway.py` into cloud vs. local test suites. Cloud tests need paid/quota awareness; local tests need Ollama running.

### 10. Automate `X-Branch-ID` Extraction (improvement on the existing manual process)
> **[MANDATORY DEFERRED] Do NOT attempt or implement until all prior items (1–9) are 100% completed and baseline stability is established.**
- **Goal:** Research automated ways to populate the `X-Branch-ID` header. The current process is manual: `.opencode/branch-id.md` is a gitignored slug set to the current branch name at task start, sent by `opencode.json` via `{file:...}` substitution. All three contract headers now live as one `.md` file each in `.opencode/`, so automation scripts only ever rewrite small text files — never the JSON config. Automation would make branch-level session attribution zero-friction; until then the manual file remains the source of truth.
- **Research directions:**
  - **Branch-ID automation:** an OpenCode plugin with an `http.request` hook that reads the active branch per request and sets `X-Branch-ID`; or a git `post-checkout` hook that rewrites `.opencode/branch-id.md`; or proxy-side mapping of `x-opencode-project` (directory hash) plus request timestamps against host git state; or upstream OpenCode support for command/git variable substitution in config values. Equivalent hooks in other clients would work the same way — the hub side is vendor-neutral.
  - **Project extraction:** derive the repository name from client workspace metadata or root-folder pathing rather than the committed `X-Project` value.
  - **Stage derivation:** Stage is always supplied explicitly via `X-Research-Stage`; do not infer it from branch names or commits.

## Phase 5: Long-Term Exploration & Value
*Downstream tools and exploratory hardware testing.*

### 11. Analysis, Export & Visualization Tooling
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

### 12. Test larger local models
When hardware allows, test larger local models beyond the 14b/16b range.
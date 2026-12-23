# Coherent Hub Research Guidelines

This document outlines the mandatory operational guidelines for using **Coherent Hub** on participating projects. These guidelines ensure that human-AI alignment tracking, request telemetry, and git commit reconciliation remain rigorous and correctly attributed across branches and tasks.

---

## 1. The Opt-In Header Contract (Telemetry Capture)

Telemetry is strictly **opt-in per request**. A request is ingested into the `ai_research` database **only** when it carries all three mandatory HTTP headers:

1. `X-Project`: Must name a project present in `PARTICIPATING_PROJECTS` (defined in `.env`, defaulting to `coherent_hub`).
2. `X-Research-Stage`: Must match one of the permitted refactoring stages configured in `VALID_RESEARCH_STAGES` (e.g., `baseline`, `admin`, `docs`, `readability`, `testing`, `ontology`).
3. `X-Branch-ID`: The manually maintained branch or task slug. This is the **sole branch identity** used to join LLM request sessions against Git commits.

### How to Deliver Headers (Client-Agnostic)
The hub is vendor-neutral: **any OpenAI-compatible client that can attach custom request headers will work.** 
* **Method doesn't matter much**, as long as the three required headers arrive with every request.
* **For OpenCode users (Recommended Setup):** 
  Create a repo-level `opencode.json` (gitignored, client-side per-user) configured to pull header values dynamically via `{file:...}` substitution from individual files in the gitignored `.opencode/` folder:
  ```json
  {
    "$schema": "https://opencode.ai/config.json",
    "providers": {
      "litellm": {
        "headers": {
          "X-Project": "{file:.opencode/project.md}",
          "X-Research-Stage": "{file:.opencode/research-stage.md}",
          "X-Branch-ID": "{file:.opencode/branch-id.md}"
        }
      }
    }
  }
  ```
  And populate the corresponding `.md` files in `.opencode/`:
  - `.opencode/project.md` — e.g., `coherent_hub`
  - `.opencode/research-stage.md` — e.g., `testing`
  - `.opencode/branch-id.md` — the active task/branch slug (e.g., `printf '%s' "$(git branch --show-current)" > .opencode/branch-id.md`).

If any of the three files/headers is missing or blank, telemetry is automatically disabled for that request with zero fallbacks.

---

## 2. Branch-by-Branch Git Reconciliation
Because Git commits do not inherently store branch names once created, and because experimental or parallel branches (e.g., comparing Kimi vs. Claude) may **never** be merged into `main`, **reconciliation must be run explicitly branch by branch before completing work on any branch.**

### Why Branch-by-Branch?
* Relying solely on `main` merge events or automated remote CI/CD workflows is insufficient:
  1. **Deleted/Unmerged Branches:** Branches that are discarded, archived, or kept unmerged in parallel model experiments would be completely invisible to post-merge CI pipelines.
  2. **Timing of Deletion:** Remote CI workflows triggered by branch deletion execute *after* the ref pointer is pruned, making it impossible for a script inspecting the repository to attribute commits to that branch name.
  3. **Human Memory:** Both researchers and AI agents easily forget to run reconciliation; establishing a disciplined routine before task closure is essential.

### How to Run Reconciliation
Whenever you finish working on a task branch—whether it is destined for a pull request, an experiment, or direct merging—run the reconciliation CLI command while that branch is actively checked out:

```bash
uv run coherent-hub reconcile <repo_path> [--project <project_name>]
```

* **Standard usage in external participating repositories:** Run it against the checked-out branch. The reconciler (`reconcile_repo`) reads the current branch name (`repo.active_branch.name`) as the `branch_id`, parses commit history, flags AI-prefixed commits (`AI:` by default), and upserts commit sizes (`numstat`) into `ai_research.repo_commits`.
* **Consistency:** This method remains identical across `coherent_hub` itself and any external participating repository.

---

## 3. Recommended Research Workflow Checklist
1. **Task Initialization:** 
   - Create and checkout a dedicated feature/experiment branch.
   - Update `.opencode/branch-id.md` to match the current branch slug.
   - Set the appropriate stage in `.opencode/research-stage.md`.
   - *Note on Concurrency:* Coherent Hub is designed around a **single researcher per branch** operational model. Ensure that parallel experiments or concurrent model comparison runs use distinct branch slugs and independent header configurations; concurrent writes from different clients sharing the same branch slug will interleave metrics.
2. **Execution:** 
   - Drive LLM agent interactions through the LiteLLM proxy (`localhost:4000/v1`) with headers attached.
   - Make commits using the agent commit prefix convention (`AI: ...`) for agent-generated changes.
3. **Task Completion / Pre-Deletion Step:** 
   - Ensure the branch is checked out.
   - Run `uv run coherent-hub reconcile .` to persist commit metrics into PostgreSQL before switching branches or pruning refs.

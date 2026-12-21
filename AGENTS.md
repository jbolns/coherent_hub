# AGENTS.md

AI agents: read the `.ai/` folder before doing anything else in this repository.
- `.ai/PROJECT.md` — project context, long-term goal, current scope
- `.ai/ARCHITECTURE.md` — services, model roster, fallback chains
- `.ai/ROADMAP.md` — deferred work (check here before "fixing" something intentionally deferred)

The `.ai/` folder is the single source of truth for project context:
- If you have not yet read the `.ai` folder, do it before continuing any task.
- Use the information in the `.ai` folder to reduce the need for indiscriminate scanning of the codebase.
- If your task modifies something in the codebase covered by documentation in the `.ai`, update any applicable files in the `.ai` folder.
- If you find pre-existing conflicts between instructions in the `.ai` folder and the codebase, seek for guidance.

# Workspace Structure Constraints
- Do NOT create `build/`, `dist/`, `out/`, or any static bundling/compilation artifact folders.
- Keep the workspace flat and minimal. 
- Run or test code directly from source files using direct interpreters (e.g., `node`, `tsx`, `python`) or native browser-ready files (vanilla HTML/JS/CSS) without setting up production build steps.

# Enabling telemetry
The repository includes optional telemetry for research purposes. All three are required for telemetry. Omitting these headers disables telemetry capture automatically.

To enable pass the required metadata headers in your client:

```html
X-Project: <project>
X-Research-Stage: <stage>
X-Branch-ID: <branch-id>
```

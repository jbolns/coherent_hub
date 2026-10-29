# AGENTS.md

AI agents: read the `.ai/` folder before doing anything else in this repository.

- `.ai/PROJECT.md` — project context, long-term goal, current scope
- `.ai/ARCHITECTURE.md` — services, model roster, fallback chains
- `.ai/ROADMAP.md` — deferred work (check here before "fixing" something intentionally deferred)

The `.ai/` folder is the single source of truth for project context:
- Never scan the codebase before reading the `.ai` folder.
- Use the information in the `.ai` folder to reduce the need for indiscriminate scanning of the codebase.
- If your task modifies something in the codebase covered by documentation in the `.ai`, update any applicable files in the `.ai` folder.
- If you find pre-existing conflicts between instructions in the `.ai` folder and the codebase, seek for guidance.

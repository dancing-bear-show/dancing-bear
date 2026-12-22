---
applyTo: ".llm/**,.claude/agents/**"
---
# LLM context and agent-definition concerns

Source of truth: `concerns/workflow-fragments.md`. The guide wins on disagreement.

LLM agents are the primary consumer. A wrong command in a capsule is an instruction to run something broken, not a stale comment.

- Every command in `FLOWS.yaml`, `COMMANDS.md`, capsules and agent definitions resolves against the real parser. `tests/core_tests/test_capsule_parser_drift.py` is the model check.
- Do not assume `./bin/<app>`: `apple-music` and `qlty` use `-assistant` wrappers; `resume` goes through `./bin/assistant resume`. `./bin/llm inventory --stdout` is authoritative.
- Counts (apps, packages, workflows, concerns) drift. Prefer a command that prints the number over a quoted number; flag a newly hardcoded count.
- `.llm/FLOWS.generated.yaml` is generated: change the generator and regenerate. Hand-maintained files such as `AGENTS_CAPSULE.yaml` must stay in sync with the CLAUDE.md agent table (`agents-capsule-role-stale`).
- A constant (model name, tier, path) stated in several context files must agree everywhere (`cross-context-constant-drift`).
- Agent definition: role matches the dispatch table, tools match what the role does, model tier matches the task (`agent-definition-role-mismatch`).
- Repo rule: keep context terse, with no content duplicated across `.llm/` files. Skip generated output paths (`out/`, `.llm/AGENTIC*.md`).

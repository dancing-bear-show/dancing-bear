# Concern Library

Code review concern guides for dancing-bear. Each file covers a domain:

| File | Domain | Concerns |
|------|--------|----------|
| correctness.md | Python correctness, type safety, logic errors | 55 |
| security.md | Security vulnerabilities, credential handling, input validation | 13 |
| tests.md | Test quality, coverage, fixture patterns (unittest) | 30 |
| patterns.md | Code patterns, CLI framework, lazy imports, plan/apply safety | 34 |
| reuse.md | DRY, intra-domain duplication, shared extraction | 4 |
| complexity.md | Cognitive complexity, nesting depth, logging hygiene, file size, parameter count | 6 |
| workflow.md | FLOWS.yaml correctness, CLI references, plan/apply order | 24 |
| workflow-fragments.md | .llm/ context files, agent definitions, generated file integrity | 19 |
| docs.md | Documentation, docstrings, CLI help text, .llm/ context staleness | 16 |
| resume-copy.md | Resume/profile copy: bullet voice, quantification, banned phrases, LinkedIn limits | 15 |
| workflow-stages.md | Workflow stage runtime concerns, model tier, tool access | 13 |
| workflow-fanout.md | Fan-out patterns, writes-to contracts, worker queue correctness | 16 |
| phone-layout.md | iOS home screen layout: icon map, folder/page structure, profile install | 7 |
| slides-yaml.md | Slide deck YAML: bullet forms, layouts, silent-drop failure modes | 13 |
| collateral-damage.md | Defects that fixes introduce: siblings, regressions, incomplete fixes, collateral doc drift | 5 |
| fix-regressions.md | Regressions introduced by review-fix runs: instance-only fixes, partial fixes, stale claims | 24 |

Used by: code review agents and the `reviewer` agent defined in CLAUDE.md.
Load guides selectively based on the file types in the diff.

**Canonical selection rules**: `concerns/selection.yaml` is the single source of truth
for which guides apply to a set of changed files. Use `./bin/workflow select-concerns
--paths p1 p2 ... [--task-type T] [--format json]` to get the guide list for any input.

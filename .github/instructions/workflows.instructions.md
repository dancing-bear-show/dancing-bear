---
applyTo: "workflows/**/*.yaml,workflows/**/*.yml,**/SKILL.md"
---
# Workflow and skill review concerns

Source of truth: `concerns/{workflow,workflow-stages,workflow-fanout,workflow-fragments}.md`. The guide wins on disagreement.

## CLI references
- Every command and flag in a stage, flow or skill example must exist. Verify against `--agentic` output, not memory. Outlook and config subcommands are dot-separated (`rules.plan`).
- Inline Python must not contain unescaped `{...}` the engine would substitute, and should run isolated (`python3 -I`) (`yaml-embedded-code-fragility`).
- Do not poll with a shell sleep loop in a stage description; use the Monitor tool or `./bin/monitor-poll`. A one-shot `sleep N` is fine (`stage-sleep-poll`).
- A pipe masks the exit status of its left side; gates need `pipefail` or a direct check.
- Verify stages that run Python need `PYTHONPATH="$PWD/src"` pinned, `./bin/py` or `make test`; bare `python3` can import another checkout.

## Stage contracts
- Every file a stage may write, including conditional and failure outputs, is listed in `writes_to` (`writes-to-undeclared-output`). `writes_to` gets no `{param}` substitution and must match the path actually written.
- A `kind: validate` stage that must emit a custom JSON object should be `kind: execute` or state its schema explicitly (`validate-kind-custom-output-contract`).
- A stage's tools must cover what its description does (a write stage needs Write; `access: read-write` when it writes).
- Read-only unit validators use `model: haiku`, a `tools:` list without Write/Edit, and `access: read-only`.
- Trivial stages are inline, not an agent. Params used by a fragment are declared in the parent; none unreferenced; no hardcoded value shadowing a param.

## Fan-out
- `fan_out.field` must be an array of objects when `key:` is set, not an array of strings (`fanout-key-scalar-array`).
- A fan-out stage must not write the gather output. Fallback schema must match the real one.
- Haiku agents must not write repo-relative paths: non-isolated stages write to `{workspace}/...`; isolated stages write under the agent's own cwd and the orchestrator copies back. If the harness blocks writes, use Sonnet.

## Fragments and includes
- `include:` blocks sit at top level, not inside `stages`. Multiple includes each need params.
- `.llm/FLOWS.generated.yaml` is not hand-edited; regenerate it. `used_by` lists, role dispatch tables and DAG header comments must match the real graph.

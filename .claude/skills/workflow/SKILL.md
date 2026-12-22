---
name: workflow
description: Execute a workflow definition. Parses YAML, compiles DAG, walks parallel groups, spawns agents per stage, handles human gates and validation.
allowed-tools: Agent, Bash, Read, Write, Edit, Glob, Grep, Task, TeamCreate, TeamDelete, SendMessage, TaskCreate, TaskUpdate, TaskList, TaskGet, Skill
skills:
  - dancing-bear-rules
---

# Workflow — DAG Execution Engine

Parse a workflow YAML definition, compile it into a parallel execution plan, walk each group by spawning the appropriate agent type, handle human gates, run validation passes, and report results.

## When to Use

- User says "run workflow X", "execute workflow X", or references a file in `workflows/`
- User wants to preview a workflow execution plan (`--dry-run`)
- User wants to resume a halted workflow from a human gate

## Usage

```
/workflow workflows/test/coverage-report.yaml
/workflow workflows/test/coverage-report.yaml --execute
/workflow workflows/test/coverage-report.yaml --workspace out/my-run
/workflow workflows/test/coverage-improve.yaml --params min_coverage=80
```

## Input Parsing

Extract these arguments from the user's request or skill args:

| Argument | Required | Default | Description |
|----------|----------|---------|-------------|
| `--workflow` / positional | Yes | -- | Path to YAML file in `workflows/` |
| `--execute` | No | false | Actually run the workflow (default is dry-run/preview) |
| `--workspace` | No | `out/{name}-{run_id}` | Override workspace directory |
| `--params` | No | -- | Trigger parameter overrides as `key=value` pairs |

---

## Execution Flow

### Step 0: Parse and Compile

Parse `--params` arguments into a dict. Then compile the workflow, passing
every parsed param — one `--params` flag per pair (`--params a=1 b=2` is a
usage error):

```bash
./bin/workflow compile <WORKFLOW_PATH> --format json \
  [--params key=value] [--params key=value]...
```

Compile enforces the workflow's `trigger.param_rules`/`required` before any
substitution. If compile or init-workspace exits non-zero, stop and report;
never substitute params into prompts yourself, since the engine's rule check
is the boundary.

Always invoke through the `./bin/workflow` wrapper.
Never use `.venv/bin/python bin/workflow`.
The wrapper re-execs under the repo `.venv` when one exists and falls back to
system Python otherwise. A hardcoded `.venv/bin/python` fails outright in a git
worktree, which never has its own `.venv` — only the main checkout does, and
`make` targets build it on demand.

This prints the compiled manifest as JSON. The top-level keys are:

| Key | Contents |
|---|---|
| `groups` | `[{group, stages, parallelism}]` — `stages` is a comma-joined string, in execution order |
| `resolutions` | one entry per stage: `{stage, index, kind, executor, human_gate, sub_workflow, template_resolved, guide_resolved, cli_commands, agent_role, agent_model, agent_isolation}` — everything needed to dispatch without re-reading the YAML |
| `contract_warnings_detail` | `[{stage, upstream, message}]` |

Read `groups` for execution order and `resolutions` for each stage's dispatch
metadata — including `agent_isolation`, which must reach `Agent()` (see 2a).

**The manifest is a routing summary, not the full stage contract.** It
deliberately does NOT carry stage descriptions, `reads_from`/`writes_to`,
`validation`, or `fan_out` source/field/key. Use it to decide execution order,
which agent to spawn, and with what model/isolation — then build the prompt
from the parsed definition or from `dispatch/*.json`, which the engine writes
per stage with the fully-rendered prompt. A fan-out stage in particular cannot
be enumerated from `resolutions`; read its `fan_out` config from the parsed
definition.

If compile fails, report the error and stop.

**If `--execute` is NOT set (dry-run):** print the execution plan and stop:

```bash
./bin/workflow compile <WORKFLOW_PATH>
```

### Step 1: Initialize Workspace

```bash
./bin/workflow init-workspace <WORKFLOW_PATH> \
  [--base-dir <WORKSPACE>] [--params key=value]...
```

This prints the workspace path. Store it. If `--workspace` was provided, pass
it as `--base-dir` (init-workspace has no `--workspace` flag; the path must be
shell-safe or it is refused). The workspace will contain `manifest.json`, `stages/`, `outputs/`,
`validation/`, `dispatch/`, and `context/` subdirectories.

Then render the stage prompts:

```bash
./bin/workflow render-dispatch <WORKSPACE> [--stage NAME ...]
```

This writes `dispatch/<NNN>-<stage>.json` and `dispatch/<NNN>-<stage>.prompt.md`
for each stage and nothing else. Build each agent prompt from the matching
`.prompt.md`. Never use `run --execute` to render prompts: it stubs outputs and
marks agent stages success.

Generate a `RUN_ID` in the format `{workflow_name}-{YYYYMMDD}-{8_hex_chars}`.

### Step 2: Walk Parallel Groups

**Critical rules for agent sessions:**

1. **One stage per agent.** Never bundle multiple stages into one agent session.
   Each stage gets its own agent.

2. **Strict DAG ordering.** Never spawn a stage until ALL stages in previous
   groups have completed and written their result files.

3. **CLI-only for external queries.** Agents must use `./bin/<tool>` CLI
   commands. Use `--agentic` or `--help` to probe CLIs; never run commands
   that create external resources in gather/execute/validate stages.

4. **Always spawn agents in the background.** Use `run_in_background=True` on
   every `Agent()` call. This allows parallel stages to run concurrently and
   keeps the main conversation responsive.

5. **Never use data from prior runs or prompt context.** Each stage must read
   ONLY from the current workspace.

6. **Never publish or create external resources unless the stage is explicitly
   a `kind: publish` stage.** Only publish stages may run `gh pr create`,
   post comments, or write outside the workspace.

7. **`isolation: worktree` requires THREE explicit steps** — inputs, outputs
   and code changes all travel separately, and missing any one of them fails
   silently rather than loudly.

   a. **Copy the stage's inputs IN before spawning it.** An isolated agent
      cannot read `{workspace}` either — the boundary applies in both
      directions.

      Copy **every declared output of every upstream stage**, preserving its
      relative path: an upstream `outputs/design.md` arrives as
      `<agent-cwd>/inputs/outputs/design.md`; an upstream `context/foo.json`
      arrives as `<agent-cwd>/inputs/context/foo.json`. This applies to every
      workspace-root prefix (`outputs/`, `validation/`, `stages/`, `dispatch/`,
      `context/` — the full list is `WORKSPACE_ROOT_PREFIXES` in
      `src/workflow/dispatch.py`). Do not collapse a dependency to one synthetic
      `<name>.json` — a stage may declare several outputs of different types
      (`design.md` AND `design.json`), and naming only one points the agent at
      a file that does not exist while silently dropping the rest. Copy each
      upstream stage's result JSON to
      `<agent-cwd>/inputs/stages/<name>.json` as well.

      The prompt built by the engine already points an isolated agent at
      `<your-cwd>/inputs/`, so skipping this leaves it reading an empty
      directory.

      **Watch for bare paths in the stage description.** A description is
      embedded in the prompt verbatim, so an instruction like "read
      `outputs/design.md`" overrides the isolation-aware input list — it
      resolves against the orchestrator's CWD, i.e. the shared tree. A stage
      that is isolated must refer to its inputs by absolute own-cwd path.

   b. **Copy back each agent's outputs — as part of THAT stage's completion,
      before releasing any dependent stage.** An isolated agent writes to its
      own cwd, never to `{workspace}` (see the workspace-lock exception below).
      As soon as the agent returns, copy every workspace-root prefix directory
      it wrote into the matching path under `{workspace}`: `outputs/`,
      `validation/`, `stages/`, `dispatch/`, and `context/` — the authoritative
      list is `WORKSPACE_ROOT_PREFIXES` in `src/workflow/dispatch.py`. Preserve
      relative paths: `<its-cwd>/context/foo.json` → `{workspace}/context/foo.json`.

      Do NOT defer this to a later stage. The completion check in 2c waits for
      each declared `writes_to` path under `{workspace}`; if the copy-back is
      deferred, that file never appears, the stage never completes, and the
      very stage meant to do the copying is never scheduled — a deadlock.

      If a declared `writes_to` file is missing from the agent's cwd after it
      returns, fail the stage — downstream stages read those files by name,
      and a missing one degrades them quietly instead of erroring.

   c. **Merge the worktree branch** so the code changes land.

   `git merge` moves **commits**, not uncommitted files. An agent that edits
   its worktree and returns without committing leaves nothing to merge — the
   merge succeeds against an empty branch and the stage reports success while
   no code lands. Any stage whose agent writes code must therefore instruct it
   to commit before finishing, and you must verify the branch is non-empty
   before merging and that the expected files exist after:

   ```bash
   git log --oneline <target-branch>..worktree-agent-{id}   # must be non-empty
   git merge --no-ff worktree-agent-{id} -m "merge stage {stage_name}"
   ```

   **Branch names.** An isolated agent runs on the generated
   `worktree-agent-<id>` branch, NOT on the workflow's target branch. A stage
   guard that requires `git branch --show-current` to equal a target branch can
   never pass inside an isolated worktree. Verify the target branch in the
   parent context, before spawning and before merging.

   Read-only agents (researcher, reviewer, Explore, unit-validator) need
   none of these steps.

8. **Validate stages must wait for all implementation output to exist.** Before
   spawning a validate agent, verify every file in `reads_from` stage's
   `writes_to` list exists at `{workspace}/{file}`. If any is missing, wait.

9. **`kind: sub-workflow` stages run inline via the `/workflow` skill:**
   ```python
   Skill(skill="workflow", args="--workflow <stage.sub_workflow> --execute ...")
   ```
   Do NOT spawn an agent — agents cannot invoke skills.

Iterate through `groups` (from the compiled manifest) in order. For each group:

#### 2a. Spawn Agents

**Normalize the stage's fields FIRST.** Three stage representations exist and
they spell the same fields differently, so every check below — including the
inline-executor check and the resume result-file path — reads through these
accessors. A compiled-manifest entry is a plain dict with no `.spec` or
`.agent`, so `stage.agent.role` raises `AttributeError` on it:

| Field | `ResolvedStage` (parsed) | `resolutions` entry (`compile --format json`) | `dispatch/*.json` |
|---|---|---|---|
| name | `stage.spec.name` | `stage` | `stage_name` |
| index | `stage.index` | `index` | `stage_index` |
| kind | `stage.spec.kind` | `kind` | `kind` |
| executor | `stage.spec.executor` | `executor` | — |
| role | `stage.spec.agent.role` | `agent_role` | `agent_type` |
| model | `stage.spec.agent.model` | `agent_model` | `model` |
| isolation | `stage.spec.agent.isolation` | `agent_isolation` | `isolation` |

```python
def _field(stage, attr_path, *dict_keys):
    """Read one field from any stage representation."""
    if isinstance(stage, dict):
        for k in dict_keys:
            if stage.get(k) is not None:
                return stage[k]
        return None
    obj = stage
    for part in attr_path.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj

# Resolve EVERY field through the accessor before any check below uses it —
# including the inline-executor check and the resume result-file path, which
# would otherwise raise NameError on the compiled-manifest path.
stage_name = _field(stage, "spec.name",     "stage", "stage_name")
stage_kind = _field(stage, "spec.kind",     "kind")
index      = _field(stage, "index",         "index", "stage_index")
executor   = _field(stage, "spec.executor", "executor")
role       = _field(stage, "spec.agent.role",      "agent_role", "agent_type")
model      = _field(stage, "spec.agent.model",     "agent_model", "model")
isolation  = _field(stage, "spec.agent.isolation", "agent_isolation", "isolation")

```

**Inline stages run directly — no agent spawned.** Check the `executor`
resolved above (on a compiled-manifest entry it is a dict key, not an
attribute):

```python
if executor == "inline":
    # Run Bash commands from the stage description directly.
    # Write output files with the Write tool.
    # Write stage result JSON to {workspace}/stages/{index:03d}-{stage_name}.json.
    continue  # skip agent-spawn path
```

**Create a team for the workflow run (once per invocation):**

```python
team_name = None
try:
    TeamCreate(
        team_name=f"wf-{workflow_name}-{run_id[:8]}",
        description=f"Workflow {workflow_name} run {run_id}",
    )
    team_name = f"wf-{workflow_name}-{run_id[:8]}"
except Exception as _team_err:
    # Already inside a team or transient error — run without sub-team panes.
    team_name = None
```

**Before spawning any agent**, check for an existing successful result:

```python
result_file = f"{workspace}/stages/{index:03d}-{stage_name}.json"
# If result_file exists and status == "success": skip this stage
```

A fan-out stage has no single result file of its own until you write one.
Each item writes `{index:03d}-{stage_name}-{position}.json` (see Fan-Out
Stages). The stage is complete when the stage-level file above exists with
`"success"`. If it is missing but every item's per-position file exists with
`"success"` — a run interrupted after the items finished — write the
stage-level file from those results FIRST, then treat the stage as complete.
Never skip it on the per-position files alone: downstream `reads_from`, status
and resume all read the unsuffixed file, so a stage marked done without one
leaves every later stage looking at nothing. Checking only the unsuffixed path
without this recovery reports a finished fan-out as never run and re-spawns
all of it.

**Parallel group:** Spawn one background agent per incomplete stage in the same
message so they run concurrently.

**Sequential group:** Spawn one agent.

**`description` is required on every Agent call.**

```python
agent_kwargs = dict(
    description=f"Stage {stage_name} — {stage_kind}",
    subagent_type=ROLE_MAP[role],
    run_in_background=True,
    prompt="...",
)
if team_name:
    agent_kwargs["name"] = stage_name
    agent_kwargs["team_name"] = team_name
if model:
    agent_kwargs["model"] = model
# REQUIRED. Omitting this is what made `isolation: worktree` a no-op: the YAML
# read as isolated while parallel code-writers shared one tree and interleaved
# edits to the same files.
if isolation:
    agent_kwargs["isolation"] = isolation
Agent(**agent_kwargs)
```

**Never drop `isolation`.** If a stage declares it, the spawned agent must get
it. A workflow whose stages say `isolation: worktree` but whose agents share a
tree will silently produce interleaved edits, and any later `git merge
worktree-agent-*` step will fail because no such branch was ever created.

Map the resolved `role` (see the accessor table above) to `subagent_type`:

The mapping is identity for every role: `subagent_type` is the role name. Keep
one row per file in `.claude/agents/`, so a stage naming any defined role can be
spawned. A role missing from this table is a `KeyError` at
`ROLE_MAP[role]` — the stage dies before writing any output, which looks like an
agent failure rather than a missing table row.

| Agent Role | subagent_type |
|------------|---------------|
| `researcher` | `researcher` |
| `code-writer` | `code-writer` |
| `code-writer-opus` | `code-writer-opus` |
| `code-writer-haiku-scaffold` | `code-writer-haiku-scaffold` |
| `doc-writer` | `doc-writer` |
| `reviewer` | `reviewer` |
| `tester` | `tester` |
| `tester-opus` | `tester-opus` |
| `critic` | `critic` |
| `unit-validator` | `unit-validator` |
| `cross-unit-validator` | `cross-unit-validator` |
| `fact-checker` | `fact-checker` |
| `Plan` | `Plan` |
| `Explore` | `Explore` |
| `ci-fixer` | `ci-fixer` |
| `ci-fixer-opus` | `ci-fixer-opus` |
| `workflow-debugger` | `workflow-debugger` |
| `haiku-reviewer` | `haiku-reviewer` |
| `thread-fixer` | `thread-fixer` |
| `workflow-author` | `workflow-author` |
| `form-spec-author` | `form-spec-author` |
| `fill-drafter` | `fill-drafter` |

`Plan`, `thread-fixer`, and `workflow-author` were missing here while live
stages already used them — `plan-remediation` in
`workflows/code/cli-standard-conformance.yaml` is `required: true` and assigns
`role: Plan`. When adding an agent definition, add its row at the same time.

If the resolved `model` is set explicitly in the YAML, pass `model=` on the
Agent call. Otherwise omit it and inherit the session model.

#### 2b. Build Agent Prompts

For each stage, construct the prompt:

1. **File access rules** (prepend to every prompt):

   > File access rules: use the Read tool (not cat/head/tail), Grep tool (not grep/rg in Bash), Glob tool (not find/ls). Reserve the Bash tool for CLI commands and subprocess execution only. Cache file contents after the first Read — never call Read on the same path twice. After editing a file with Edit, do NOT re-read it to verify. The only exception: reading a file for the first time after a different agent wrote it.

2. **Workspace lock** (immediately after file access rules):

   > Workspace: {workspace} — write ALL output files under this exact path. Do NOT create subdirectories outside this path.

   **Exception — isolated stages.** For a stage with `isolation: worktree`,
   this instruction is wrong and must be replaced. The agent runs in its own
   git worktree and is not permitted to write the shared `{workspace}`; a
   bare relative path resolves against the orchestrator's CWD (the shared repo
   tree), leaking outside the worktree. Use instead:

   > Workspace: you run in your OWN git worktree. Write ALL output files to absolute paths under YOUR cwd (e.g. `<your-cwd>/outputs/<name>`, `<your-cwd>/context/<name>`). Do NOT write to {workspace}/... and do NOT use bare relative paths.

   The orchestrator is then responsible for copying those outputs back into
   the matching paths under `{workspace}` (every directory in
   `WORKSPACE_ROOT_PREFIXES`: `outputs/`, `validation/`, `stages/`, `dispatch/`,
   `context/`) after the stage completes and before any downstream stage reads
   them — see rule 7b above. Skipping the copy-back leaves the monitor waiting
   for a file in the shared workspace that the agent never wrote there, so the
   stage can never signal completion.

3. **Input data**: for each entry in `reads_from`, read the actual output files
   now (with the Read tool) and inline relevant content into the prompt. Do NOT
   assume what upstream stages produced — read the files.

4. **Output instructions**: for each entry in `writes_to`, tell the agent to
   write to `{workspace}/{file}`. Path resolution:
   - Bare filenames → `{workspace}/outputs/{name}`
   - Paths starting with `outputs/`, `validation/`, `stages/`, `dispatch/`,
     `context/` → `{workspace}/{path}` (workspace-root)
   - Any other path → `{workspace}/outputs/{path}`
   The engine's single copy of this rule is
   `workflow.dispatch.writes_to_relpath` (prefixes in `WORKSPACE_ROOT_PREFIXES`).

5. **Stage description verbatim**: copy CLI commands exactly as written —
   never paraphrase or substitute command names.

   **Inline the prompt; never delegate by file pointer.** Pass the full
   rendered prompt as the `Agent()` prompt text. A prompt that only says
   "read your instructions from <file>" is refused: on the first live run of
   review-fix-threads, a `reviewer` agent declined its triage stage when
   handed a pointer, and accepted the same stage once the rendered prompt was
   inlined. An agent cannot tell a pointer from an injection, and it should
   not have to try.

6. **Data provenance rule**:

   > Data provenance rule: use ONLY data from workspace files and CLI command outputs. Do not cite numbers or facts from prompt context. Every claim must trace to a file you read or a command you ran.

7. **Completion**: end every prompt with:

   > Finally, use the Write tool to create {workspace}/stages/{index:03d}-{stage_name}.json with:
   > {"stage_name": "...", "stage_index": N, "status": "success", "started_at": "<ISO8601>", "finished_at": "<ISO8601>", "duration_ms": <ms>, "output_files": [...], "data": {<summary>}, "errors": []}

#### 2c. Collect Results — WAIT FOR ALL AGENTS IN GROUP

**Use Monitor (not bare sleep loops) to wait for stage completion:**

```python
Monitor(
    description=f"Waiting for {stage_name} result + outputs",
    persistent=False,
    timeout_ms=300000,
    command=f"""
until ls {workspace}/stages/{index:03d}-{stage_name}.json 2>/dev/null \
   && ls {workspace}/{writes_to_file} 2>/dev/null; do sleep 5; done
python3 -I -S -c "
import json
s = json.load(open('{workspace}/stages/{index:03d}-{stage_name}.json'))
print(f'{stage_name}: {{s[\"status\"]}}')
"
"""
)
```

When waiting for multiple parallel stages, launch one Monitor per stage.

**Reap early finishers within the group.** As each Monitor fires:

```python
result = json.load(open(f"{workspace}/stages/{idx:03d}-{stage_name}.json"))
if result["status"] in ("success", "failed"):
    SendMessage(to=stage_name, message={"type": "shutdown_request"})
    # wait for shutdown_approved, then continue waiting for remaining siblings
```

**Verification before advancing:**

```bash
# Stage result must exist and show success:
python3 -I -S -c "import json; s=json.load(open('{workspace}/stages/{N:03d}-{stage}.json')); assert s['status']=='success', s"
# Every writes_to output must exist:
for file in {group_writes_to}; do
    ls {workspace}/${file} || echo "MISSING: ${file}"
done
```

After confirming all results:

1. Read each stage result and check status:
   - Required stage failed → halt and report
   - Optional stage failed → log warning and continue

2. **Output contract checks** (if `validates_output` is set on the stage):
   Read the compiled manifest's `validates_output` list for this stage. For
   each check, verify the file exists and (if `checks: [schema]`) validate
   it against the declared schema. If any check fails, send a correction
   message to the still-open agent, wait up to 1 correction round, re-check.
   Mark the stage failed if checks still fail after 1 correction.

3. **Reap completed agents** before spawning the next group:
   ```python
   for agent_name in completed_group_agents:
       SendMessage(to=agent_name, message={"type": "shutdown_request"})
   # wait for shutdown_approved from each
   ```
   Every group boundary is a reap point. Don't accumulate open agents.

   **`idle_notification` ≠ done.** Agents using Monitor emit
   `idle_notification` while waiting. Never send `shutdown_request` to an
   agent that sent only an `idle_notification`. Wait for a substantive result
   message before reaping.

4. Check for human gates (see Step 3).

5. Only then proceed to the next group.

### Step 3: Human Gate Handling

When a stage has `human_gate: true` and completed successfully:

1. Read and display the stage's output files to the user.
2. Present a summary of what was produced.
3. Wait for user input:
   - `approve` — continue to the next group
   - `reject` — halt the workflow
   - `drop N` — remove finding/item N, rewrite the file, continue
   - `edit N field=value` — modify item N, rewrite the file, continue
   - `add: "description"` — append a new item, rewrite the file, continue
4. After amendments, write an updated stage result reflecting the edits.

### Step 4: Validation Stages

For validation stages, build the prompt from the stage's `ValidationSpec`
(criteria + max_revisions) and the target data from `reads_from` stages.

#### Strategy: `unit`

Spawn parallel `unit-validator` agents, one per unit in the output list.

#### Strategy: `cross_unit`

Spawn a single `cross-unit-validator` agent across all outputs.

#### Strategy: `adversarial`

Two waves:
1. **Challengers**: reviewer agents challenge claims → write to `{workspace}/validation/challenges/`
2. **Evidence**: researcher agents gather evidence → write to `{workspace}/validation/evidence/`

Then apply corrections to source outputs.

#### Strategy: `deliverable`

Spawn a single `unit-validator` with goal-driven criteria from the stage spec.

#### Strategy: `fact_check`

Spawn a single `fact-checker` agent.

#### Findings Format

All validators write findings as a JSON array:

```json
[
  {
    "id": "F-001",
    "status": "PASS | FAIL | WARN",
    "claim": "...",
    "expected": "...",
    "actual": "...",
    "severity": "critical | minor | info",
    "category": "accuracy | consistency | completeness | cross_reference",
    "source": "<file or CLI command used to verify>",
    "fix": "..."
  }
]
```

Write findings to `{workspace}/validation/{stage_name}-findings.json`.

### Step 5: Completion

After all groups have executed:

1. Read all stage results from `{workspace}/stages/`.
2. Compute summary: total stages, succeeded, failed, skipped, total duration.
3. Report final status: `success`, `failed`, or `halted`.
4. List output files with their paths.
5. **Shut down the workflow team:**
   ```python
   for agent_name in last_group_agents:
       SendMessage(to=agent_name, message={"type": "shutdown_request"})
   # wait for shutdown_approved
   TeamDelete()
   ```

---

## Agent Prompt Templates

### Prompt Construction Rules

1. **Lead with the action.** First sentence: an imperative naming a tool and
   what to do. Background goes after.

2. **No fenced code blocks for commands.** Write CLI commands as plain indented
   text under "Execute with the Bash tool:".

3. **Name the tools explicitly.** "Use the Bash tool to run:" not "run".

4. **Completion is the last instruction.** End with "Finally, use the Write
   tool to create {result_path} with {result_json}."

5. **Two-action minimum for CLI stages: Bash then Write.**

6. **Prepend file access rules and workspace lock to every prompt.**

### Gather Stage (researcher)

```
File access rules: use the Read tool (not cat/head/tail), Grep tool (not grep/rg in Bash), Glob tool (not find/ls). Reserve the Bash tool for CLI commands only. Cache file contents after the first Read.

Workspace: {workspace} — write ALL output files under this exact path.

Data provenance rule: use ONLY data from workspace files and CLI command outputs. Every claim must trace to a file you read or a command you ran.

Stage: {stage_name} in workflow {workflow_name}

{stage_description}

Output files to produce:
  {workspace}/{writes_to file 1}
  {workspace}/{writes_to file 2}

Finally, use the Write tool to create {workspace}/stages/{index:03d}-{stage_name}.json with:
{"stage_name": "{stage_name}", "stage_index": {index}, "status": "success",
 "started_at": "<ISO8601>", "finished_at": "<ISO8601>", "duration_ms": <ms>,
 "output_files": [<paths written>], "data": {<brief summary>}, "errors": []}
```

### Execute Stage (code-writer / doc-writer / tester)

```
File access rules: use the Read tool (not cat/head/tail), Grep tool (not grep/rg in Bash), Glob tool (not find/ls). Reserve the Bash tool for CLI commands only. Cache file contents after the first Read.

Workspace: {workspace} — write ALL output files under this exact path.

Data provenance rule: use ONLY data from workspace files and CLI command outputs.

Use the Read tool to load these input files:
  {workspace}/{reads_from stage 1's writes_to file}
  {workspace}/{reads_from stage 2's writes_to file}

Stage: {stage_name} in workflow {workflow_name}

{stage_description}

Output: use the Write (or Edit) tool to create {workspace}/{writes_to path}.

Finally, use the Write tool to create {workspace}/stages/{index:03d}-{stage_name}.json with:
{"stage_name": "{stage_name}", "stage_index": {index}, "status": "success",
 "started_at": "<ISO8601>", "finished_at": "<ISO8601>", "duration_ms": <ms>,
 "output_files": [<paths written>], "data": {<brief summary>}, "errors": []}
```

### Inline Stage (executor: inline — runs in main orchestrator session)

No agent is spawned. The orchestrator executes the stage directly:

1. Use the Bash tool for each command in the stage description.
2. Use the Write tool to create each file in `writes_to` at
   `{workspace}/{file}` (workspace-relative path as written in the YAML).
3. Write the stage result at `{workspace}/stages/{index:03d}-{stage_name}.json`.

On any command failure, set `"status": "failed"` and populate `"errors"`. If
`required: true`, halt the workflow after writing the result file.

### Validation Stage (unit-validator / reviewer / fact-checker)

```
File access rules: use the Read tool (not cat/head/tail), Grep tool (not grep/rg in Bash), Glob tool (not find/ls). Reserve the Bash tool for CLI commands only. Cache file contents after the first Read.

Workspace: {workspace} — write ALL output files under this exact path.

Data provenance rule: use ONLY data from workspace files and CLI command outputs. Every claim must trace to a file you read or a command you ran.

Use the Read tool to load:
  {workspace}/{reads_from stage's writes_to files}

Stage: {stage_name} — validating outputs from {source_stage} in workflow {workflow_name}
Strategy: {validation_strategy}

Criteria:
{criteria, one per line}

Return findings as a JSON array. Each finding:
{"id": "F-NNN", "status": "PASS|FAIL|WARN", "claim": "...", "expected": "...",
 "actual": "...", "severity": "critical|minor|info", "category": "...",
 "source": "<file or command>", "fix": "..."}

Use the Write tool to create {workspace}/validation/{stage_name}-findings.json.
Use the Write tool to create {workspace}/validation/{stage_name}-summary.md.

Finally, use the Write tool to create {workspace}/stages/{index:03d}-{stage_name}.json with:
{"stage_name": "{stage_name}", "stage_index": {index}, "status": "success",
 "started_at": "<ISO8601>", "finished_at": "<ISO8601>", "duration_ms": <ms>,
 "output_files": ["...findings.json", "...summary.md"], "data": {<counts>}, "errors": []}
```

---

## Error Handling

### Parse/Compile Failure

Report the error from `./bin/workflow compile` and stop.

### Stage Execution Failure

Required stage failed:
1. Write the failure result to `{workspace}/stages/`.
2. Report which stage failed and the error.
3. Halt — do not run downstream stages.

Optional stage failed:
1. Write the failure result.
2. Log the failure.
3. Continue (downstream stages that `reads_from` this stage receive empty input).

### Validation Failures — Correction Cycle

If validation finds **critical** findings:

1. Count critical findings. If zero, continue.
2. Check `max_revisions`. If 0, halt and report unresolved issues.
3. Spawn a **correction agent** (same role as the execute stage that produced the output):
   ```python
   Agent(
       description=f"Fix {N} critical findings in {output_file}",
       subagent_type="doc-writer",  # or whatever produced the original output
       prompt=f"""
   Fix ONLY the critical findings listed below. Do not rewrite sections that passed.
   Every correction must be traceable to source data in the workspace.

   Critical findings:
   {list each with: claim, expected, actual, fix}

   Source data:
   {reads_from paths}

   Overwrite: {workspace}/{output_file}
   Write correction log: {workspace}/validation/corrections-applied.json
   """,
       ...
   )
   ```
4. After correction completes, re-run the validation stage (decrement `max_revisions`).
5. If critical findings remain after `max_revisions` cycles, halt and report.

---

## Resume Support

**Always check for existing results before spawning agents** — same logic for
fresh runs and resumes.

Before spawning an agent for any stage:

```bash
ls {workspace}/stages/*-{stage_name}.json 2>/dev/null
ls {workspace}/stages/*-{stage_name}-[0-9]*.json 2>/dev/null   # fan-out items
```

The second pattern matters for a fan-out stage: its per-item results are
suffixed with the item's position, so the first glob does not match them. A
fan-out stage with no stage-level result is resumed item by item — re-run only
the positions whose file is missing or not `"success"`.

- `"success"` → skip, use existing result
- `"failed"` or `"pending"` → re-run
- File missing → run (never attempted)

### Resuming a specific workspace

If the user provides a workspace path (e.g., "resume out/coverage-report-..."):

1. Read `{workspace}/manifest.json` to get the YAML path and trigger params.
2. Re-parse and re-compile the workflow.
3. Scan `{workspace}/stages/` for existing results.
4. For each parallel group:
   - All stages `success` → skip the group
   - Any missing or failed → run only those stages
5. Continue with remaining groups.

### Forcing a re-run

If the user says "re-run stage X":
- Delete `{workspace}/stages/*-{stage_name}.json`
- Delete `{workspace}/{stage_writes_to_files}`
- Re-run the stage.

---

## Fan-Out Stages

If a stage has `fan_out` defined, check `fan_out.mode`:

### mode: agent (default)

1. Read the output file from the `fan_out.source` stage.
2. Parse JSON and extract the array at `fan_out.field`.
3. For each item, spawn a separate background agent:
   ```python
   import json
   import re

   # The key value is untrusted prior-stage JSON, and it is substituted into
   # the WHOLE prompt -- including writes_to entries such as
   # `analysis/domain-{domain}.json`, not only the result path. Validate it
   # once, before any substitution: a value that is not a plain filename
   # segment ("../../outside", "a/b", "$(id)") fails that item instead of
   # being spliced into a path.
   SAFE_KEY_VALUE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")

   # Same accessors as the single-agent path — a compiled-manifest stage is a
   # plain dict with no `.agent`, so read role/isolation through _field().
   role = _field(stage, "spec.agent.role", "agent_role", "agent_type")
   isolation = _field(stage, "spec.agent.isolation", "agent_isolation", "isolation")
   for position, item in enumerate(items):          # position fills {fan_out_index}
     value = str(item[fan_out.key])
     if not SAFE_KEY_VALUE.fullmatch(value):
       # Record the item as failed BEFORE skipping it. Step 5 waits on every
       # position's result file, so an item skipped without one hangs the
       # whole fan-out until the monitor times out. Name the rejected key by
       # position only -- never echo the value, which is untrusted.
       Write(f"{workspace}/stages/{index:03d}-{stage_name}-{position}.json", json.dumps({
           "stage_name": stage_name, "stage_index": index, "status": "failed",
           "output_files": [], "data": {"position": position},
           "errors": [f"item {position}: fan_out.key value is not a safe filename segment"],
       }))
       continue
     fan_kwargs = dict(
         description=f"Stage {stage_name} — {position}",
         subagent_type=ROLE_MAP[role],
         run_in_background=True,
         # Two substitutions over the rendered prompt, both at EVERY site:
         #   "{<key>}"          -> value (validated above)
         #   "{fan_out_index}"  -> position
         # The engine leaves both literal on purpose (one prompt serves every
         # item). The result path uses ONLY {fan_out_index}; any writes_to
         # path that names the key gets the validated value. The prompt's
         # Fan-out section tells the agent to fail if either braced
         # placeholder survives.
         prompt="...",
     )
     if team_name:
         fan_kwargs["team_name"] = team_name
         fan_kwargs["name"] = f"{stage_name}-{position}"
     # Fan-out writers sharing one tree is the worst case: N agents, same files.
     if isolation:
         fan_kwargs["isolation"] = isolation
     Agent(**fan_kwargs)
   ```
4. All fan-out agents run in parallel (same group).
5. Collect all results (one Monitor per agent) before advancing. Wait on each
   item's own STAGE RESULT, `{workspace}/stages/{index:03d}-{stage_name}-{position}.json`
   — the unsuffixed path in 2c's Monitor template never appears for a
   fan-out, so waiting on it hangs until timeout. That stage result is the
   completion signal every fan-out agent writes: the engine puts it in each
   item's Completion section. It is separate from whatever the stage produces
   as OUTPUT — `review-fix-threads`' `fix-threads`, for example, writes its
   work to `outputs/fixes/<file_id>.json`, and `fix-aggregate` reads those.
   Wait on the stage result for completion; let the next stage read the
   outputs where its own contract says they are.
6. Once every item has finished, write the stage-level
   `{workspace}/stages/{index:03d}-{stage_name}.json` summarising them, so
   resume and downstream `reads_from` see one result for the stage. Its
   `status` is `"success"` only when EVERY per-position result is
   `"success"`. If any item is `"failed"` or missing — including an item
   rejected above for an unsafe key — write `"status": "failed"` and list
   each failed position in `errors`. A failed required stage halts the run
   like any other; never write a successful summary over a failed item.

### mode: worker_queue

Headless, CLI-only fan-out — no agents spawned. The Python dispatcher
(`src/workflow/dispatchers.py`'s `WorkerQueueDispatcher`) enqueues one
`Job(type="workflow_stage")` per fan-out item via `worker.queue.enqueue`,
substituting `{key}` into `fan_out.script`. Each job returns `pending`
immediately; a worker (`./bin/worker run-once` or the daemon) processes it
asynchronously via `src/worker/handlers.py`'s `handle_workflow_stage`. Same
applies to a single stage with `executor: worker_queue` (no `fan_out`
needed). See `workflows/demo/worker-queue-stage.yaml` and
`workflows/demo/worker-queue-fanout.yaml` for runnable examples.

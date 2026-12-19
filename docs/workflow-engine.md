# Workflow Engine

A YAML DAG runner for multi-step tasks. You describe a task as a set of
**stages**; the engine works out what can run in parallel, spawns an agent per
stage, and collects each stage's output files into a run **workspace**.

Dozens of workflows ship with the repo under `workflows/`. Run
`./bin/workflow list` (or `--format json` to count them) for the authoritative
catalog — this doc deliberately does not restate a number, because a written one
goes stale on the next merge. Note that not every YAML under `workflows/` is
runnable: files marked `fragment: true` are includes, so a file count overstates
the catalog.

New to the repo? Start with [getting-started.md](getting-started.md) for setup.
This doc assumes you can already run `./bin/workflow`.

## Why it exists

The multi-step processes here started as ad-hoc prompt sequences: review a PR,
sweep complexity, tailor a resume, apply mail filters. Re-running one meant
re-deriving the steps, and they drifted every time. A workflow makes the process
a checked-in artifact: same stages, same dependencies, same human sign-off
points on every run.

So **check for an existing workflow before doing multi-step work by hand.**
Reinventing one produces a second, diverging implementation.

```bash
./bin/workflow list | grep -i mail       # narrow by intent
```

## Commands

```bash
./bin/workflow list                        # list available workflows
./bin/workflow lint <file>                 # validate YAML, no execution
./bin/workflow parse <file>                # show parsed structure
./bin/workflow compile <file>              # show the execution plan / parallel groups
./bin/workflow run <file>                  # dry-run (default)
./bin/workflow run <file> --execute        # execute for real
./bin/workflow status <workspace-dir>      # status of a run
```

28 subcommands in all (the `sweep-record` and `fleet` groups count once each);
`./bin/workflow --agentic --agentic-format json --agentic-compact` is authoritative.

`run` defaults to **dry-run**. Nothing executes until you pass `--execute`.
Override trigger params with repeatable `--params key=value`:

```bash
./bin/workflow run workflows/mail/mail-filter-apply.yaml \
  --params profile=gmail_personal --params dry_run=true
```

### Run management

| Subcommand | Purpose |
|---|---|
| `init-workspace` | Create workspace dir, write `manifest.json` + `plan.json`, print path |
| `render-dispatch <workspace>` | Write per-stage `dispatch/<NNN>-<stage>.json` + `.prompt.md` (`--stage` repeatable) |
| `resume <workspace>` | Show stages that need re-running; exit 0 if all done, exit 2 if stages remain |
| `validate-fragment <file>` | Validate a `fragment: true` YAML (not a full workflow); use instead of `lint` |
| `check-params <workspace>` | Validate params from a workspace JSON file; exit 0 pass, 1 fail |
| `set-state <workspace> <stage>` | Write a stage-result marker for a stage finished outside the orchestrator |
| `seed-pr-lifecycle <workspace> <prefix> --pr N` | Mark every stage of an included PR fragment `success` for one PR |

#### Recovering a stuck run

When a stage's work was finished by hand (for example a PR opened and merged by
a separately dispatched agent), record it instead of re-running it:

```bash
./bin/workflow resume <workspace>                       # which stages still need a run
./bin/workflow set-state <workspace> build --note "fixed by hand"
./bin/workflow seed-pr-lifecycle <workspace> pr --pr 711 --url <pr-url>
./bin/workflow run <file> --execute --workspace <workspace>   # continue from there
```

Markers are written through the engine's own `StageResult` writer as
`stages/NNN-<stage>.json`, with `metadata.seeded_by` and `seeded_at`. The index
defaults to the highest existing index plus one, so a new marker supersedes an
older (for example `failed`) one rather than editing it. The workspace must
hold a `manifest.json` and the stage must appear in its `plan.json`; a name outside it, an unsafe name, or a non-object
`--data` exits 1 without writing. `seed-pr-lifecycle` reads stage names from
`--fragment` (default `workflows/shared/pr-open-and-wait-ci.yaml`), checks every
`<prefix>-<stage>` before the first write, and stores `pr_number` and `url` on
the `open-pr` stage.

`run --workspace` resumes by keeping every stage that has any `success` marker,
so `set-state --status failed` does not force a re-run there; `resume` reports
the newest marker.

### Fleet: one workflow over many items

`fleet` tracks a single workflow fanned out over a list of items in a ledger at
`<data-home>/workflow-fleet/<slug>/ledger.json` (see "Generated Output Location"
in `CLAUDE.md`), so a long fan-out is resumable batch by batch.

| Subcommand | Purpose |
|---|---|
| `fleet run <file> --fan-over items:a,b\|file:<path> --fan-param 'k={item}'` | Add items to the ledger; init a workspace per item in the next batch and mark it `running` |
| `fleet status <file>` | Progress bar plus per-item status (`--filter <status>`) |
| `fleet report <file>` | Per-item stage progress read from each workspace, plus status totals |
| `fleet mark <file> <item> <status>` | Record an outcome (`running`/`done`/`failed`/`skipped`) |
| `fleet reset <file> --filter <status> \| --items a,b` | Return items to `pending` |

```bash
./bin/workflow fleet run workflows/x.yaml --fan-over file:items.txt \
  --fan-param 'target={item}' --batch-size 5 --dry-run     # preview, writes nothing
./bin/workflow fleet run workflows/x.yaml --fan-over file:items.txt --fan-param 'target={item}' --batch-size 5
# run each printed workspace with the /workflow skill, then:
./bin/workflow fleet mark workflows/x.yaml <item> done
```

`fleet run` never executes stages. `run --execute` stubs agent stages that lack
generate/template outputs and records them `success`, so shelling out to it per
item would mark a fleet done with no work performed; the `/workflow` skill is
the executor, and `fleet mark` records what it did. `mark ... done` exits 1
while the item's workspace still has stages that `resume` would re-run, unless
`--force`. A `failed` item picked up by the next batch keeps its workspace, so
the retry resumes; `reset` clears the workspace for a fresh start. Writes to
the ledger hold an `flock` on `ledger.lock`, so parallel `mark` calls are safe.

### Review-thread remediation helpers

These are plumbing subcommands used by the `review-fix-threads` workflow internals.

| Subcommand | Purpose |
|---|---|
| `check-fix-index` | Fail unless every `fix-index.json` entry has a unique `id` and filename-safe `file_id` |
| `thread-fingerprints` | Print each `threads.json` entry's `database_id` and body fingerprint as JSON |
| `check-thread-ids` | Id-coherence gate: compare `triage.json` thread ids vs `threads.json`; exit 0 pass, 1 halt |
| `aggregate-fix-results` | Merge `fixes/<file_id>.json` into `fix-results.json`, verifying identity |
| `snapshot-dirty` | Record the checkout's dirty/untracked paths and content hashes as JSON |
| `check-unlisted` | Exit 1 if a path changed since the snapshot is absent from `fix-results` files_changed |
| `merge-fix-results` | Merge `fix-results.json` and `refix-results.json` into a combined file |
| `review-rounds` | Fetch PR bot-review-round data and write per-PR JSON + summary |

### Concern swarm / sweep

| Subcommand | Purpose |
|---|---|
| `sweep-record` | Per-commit evidence that the concern swarm ran (or was waived); required before `open-pr` |
| `select-concerns` | Select concern guides for given file paths and optional task type |
| `parse-overview` | Parse a Copilot `ccr-overview-v2` review body into structured findings |
| `count-sweep` | Count lines matching a regex under repo-relative paths; prints `{hits, files}` |
| `count-blocking` | Derive the blocking-finding count from `sweep-findings.json`; exit 2 on malformed input |

### Path and workspace guards

| Subcommand | Purpose |
|---|---|
| `check-paths` | Exit non-zero if any path escapes the repo or touches protected dirs (`.git`, `.github`, `.claude`, `.envrc`) |

## Anatomy of a workflow

A workflow file has four top-level keys (`name`, `version`, `description`,
`trigger`) plus a list of `stages`.

Each stage carries:

| Field | Purpose |
|---|---|
| `name` | stage identifier, referenced by `depends_on` / `reads_from` |
| `kind` | `gather`, `propose`, `execute`, `validate`, `publish`, or `sub-workflow` |
| `description` | the instruction sent to the agent (see gotcha 1) |
| `agent.role` | which agent definition runs it (`researcher`, `reviewer`, `code-writer`, `tester`, …) |
| `depends_on` | upstream stage names; these form the DAG |
| `reads_from` | upstream stages whose artifacts get wired into this stage's inputs |
| `writes_to` | output filenames this stage produces (see gotcha 2) |
| `human_gate` | `true` pauses the run for sign-off after this stage |
| `validates_output` | `path` + `checks` such as `[is_json, is_dict]` |
| `validation` | `strategy` + `criteria` for `kind: validate` stages |
| `sub_workflow` | path to another workflow YAML; required by `kind: sub-workflow` |

`depends_on` is the only thing that orders stages. Stages with no dependency
relationship share a parallel group and run concurrently.

A `kind: sub-workflow` stage runs another workflow: the agent dispatcher invokes
the `/workflow` skill on the YAML named in `sub_workflow`. The two fields are a
strict pair. Setting one without the other is a parse error, in either direction
(`src/workflow/parser_fields.py:286`), so unlike the two traps below the parser
does catch this one. No checked-in workflow uses the kind yet.

`./bin/workflow run` handles these stages normally — they route through the
agent dispatcher like any `validate` stage (`dispatchers.py:344`).

> **Don't confuse `kind: sub-workflow` with `executor: inline`.** They are
> separate fields. `executor` defaults to `agent` and is what decides *who* runs
> a stage; `kind` describes *what the stage is for*. `executor: inline` means
> the Claude `/workflow` skill orchestrator runs the stage in its own session,
> and the Python runner raises `NotImplementedError` for it
> (`dispatchers.py:360`). A sub-workflow stage left at the default executor is
> unaffected.

## Worked example: mail-filter-apply

`workflows/mail/mail-filter-apply.yaml` is a clean four-stage
gather → propose → gate → execute → validate pipeline.

```mermaid
---
title: mail-filter-apply — stage DAG
---
flowchart TB
    A["gather-current-filters<br/>kind: gather · role: researcher"]
    B["propose-plan<br/>kind: propose · role: reviewer"]
    G{{"HUMAN GATE<br/>run pauses for sign-off"}}
    C["execute-apply<br/>kind: execute · role: researcher"]
    D["validate-applied<br/>kind: validate · role: reviewer"]

    A -->|"outputs/current-filters.json"| B
    B --> G
    G -->|"approved"| C
    C -->|"outputs/apply-result.json"| D

    A -.->|writes| A1["outputs/current-filters.json"]
    B -.->|writes| B1["outputs/filter-plan.json"]
    C -.->|writes| C1["outputs/apply-result.json"]

    classDef gate fill:#fde68a,stroke:#b45309,stroke-width:3px,color:#000
    classDef artifact fill:#e0f2fe,stroke:#0369a1,color:#000
    class G gate
    class A1,B1,C1 artifact
```

The header declares the trigger and its default params:

```yaml
name: mail-filter-apply
version: "1.0"
trigger:
  source: manual
  params:
    profile: gmail_personal
    dry_run: "true"
```

Stage 1 gathers state and declares the file it produces. `{profile}` in a
`description` is substituted from trigger params:

```yaml
  - name: gather-current-filters
    kind: gather
    description: >
      Gather the current mail filter state from all providers.
      Run:
        ./bin/mail-assistant filters list -- --format json --profile {profile}
      Write the output to outputs/current-filters.json.
    agent:
      role: researcher
    writes_to:
      - outputs/current-filters.json
```

Stage 2 proposes a plan and stops the run for a human:

```yaml
  - name: propose-plan
    kind: propose
    human_gate: true
    ...
    depends_on: [gather-current-filters]
    reads_from: [gather-current-filters]
    writes_to:
      - outputs/filter-plan.json
```

Stage 3 applies the approved plan and asserts the shape of its own output:

```yaml
  - name: execute-apply
    kind: execute
    ...
    depends_on: [propose-plan]
    validates_output:
      - path: outputs/apply-result.json
        checks: [is_json, is_dict]
```

Stage 4 checks the result against explicit criteria:

```yaml
  - name: validate-applied
    kind: validate
    agent:
      role: reviewer
    validation:
      strategy: unit
      criteria:
        - All planned filters are present in the apply result
        - No unplanned filter deletions occurred
        - apply-result.json contains no error keys
    depends_on: [execute-apply]
    reads_from: [execute-apply]
```

Compiling shows a fully serial chain — each stage depends on the previous, so
`max_parallelism` is 1:

```
$ ./bin/workflow compile workflows/mail/mail-filter-apply.yaml
name: mail-filter-apply
total_stages: 4
total_groups: 4
max_parallelism: 1
```

Drop the `depends_on` edges between independent stages and they collapse into
one group and run together.

## Engine lifecycle

```mermaid
---
title: Workflow engine lifecycle
---
flowchart LR
    Y["workflow.yaml"] --> P["parse<br/>parser.py"]
    P --> V["validate DAG<br/>parser_validate.py"]
    V --> C["compile<br/>compiler.py"]
    C --> M["manifest<br/>parallel groups"]
    M --> O["orchestrate<br/>orchestrator.py"]

    O --> S1["stage agent"]
    O --> S2["stage agent"]
    S1 --> W["workspace"]
    S2 --> W

    W --> W1["outputs/"]
    W --> W2["stages/"]
    W --> W3["validation/"]

    O -.->|"human_gate: true"| H{{"pause for sign-off"}}
    H -.->|"approved"| O

    classDef gate fill:#fde68a,stroke:#b45309,stroke-width:3px,color:#000
    class H gate
```

`compiler.py` topologically sorts stages into parallel groups. It isolates any
stage with `human_gate: true` into its own group, so the orchestrator can pause
after it. Stage descriptions invoking a repo CLI compile to a shell command. The
compiler inserts a `--` separator before flags for most CLIs, exempting `llm`
and `docs` via `_NO_SEPARATOR_CLIS` (`src/workflow/compiler.py:50`).

Each stage writes its `writes_to` files under `outputs/` in the run workspace,
plus a per-stage result JSON under `stages/`.

## Authoring gotchas

Two traps `./bin/workflow lint` **cannot** catch. Lint validates structure, and
both are structurally valid.

### 1. `kind: validate` and `description`

`_validate()` in `src/workflow/dispatch.py` emits `stage.spec.description` under
a `## Task` heading (via the shared `_task_section()`, the same one `_header()`
uses), followed by the criteria, domain rules, and target data. Before this was
fixed the description was silently dropped and a stage like `scan-reuse` rendered
as a bare criteria list.

The generic block (`## Findings Format`, a JSON array of F-001-style findings)
is still appended. When the description defines its own output schema (for
example a top-level `{critical, minor, passed}` object or `all_green` boolean),
the prompt says the Task schema takes precedence. That is an instruction to the
agent, not enforcement: a stage that must write one exact object is more
reliable as `kind: execute`, which carries no generic findings block.

```yaml
- name: check-output
  kind: validate
  description: Confirm every row has a non-null id.   # rendered under ## Task
  validation:
    strategy: unit
    criteria:
      - Every row has a non-null id
```

### 2. Brace handling in stage descriptions

**Placeholder grammar** (`src/workflow/placeholders.py`): a placeholder is
`{ident}` where `ident` is `[A-Za-z_]\w*` (ASCII; uppercase allowed). Tokens
that don't match — regex quantifiers like `{2,40}`, bare `{}` — are never
placeholders. A closing `}` that belongs to surrounding JSON, e.g.
`{"v": {name}}`, does not prevent `{name}` from matching.

`{name}` matching a trigger param is substituted with the param's value.
Unknown `{name}` references are left as-is. `{{name}}` and `${name}` are not
placeholders and are left verbatim; `{{` renders as literal doubled braces in
the agent prompt — it is **not** an escape sequence for `{`. There is no way to
render a literal `{name}` when `name` is a declared trigger param: backtick
wrapping does not stop substitution (only the lint check skips backticks),
and `{{name}}` renders `{{name}}` rather than `{name}`.

**Lint checks** (`src/workflow/linter.py`):
- *Undeclared-variable* (warning without `--strict`, error with `--strict`):
  fires when a `{ref}` in a description is not in `trigger.params` or the
  runtime builtins (`workspace`). Skips `{ref}` inside a backtick code span.
- *Escape-brace* (warning): fires when a stage description contains `{{` that
  is not `${{` (GitHub Actions), `{{.` (Go template), or inside a backtick span.
  Use single braces for JSON examples and code snippets.

**Criteria** undergo the same param substitution. When a criterion references
exactly one trigger param whose value is `|`-separated, the criterion is split
into one entry per `|`-delimited item (whitespace stripped, empty items
dropped), substituted into the criterion's own prefix and suffix. If every
segment is empty (e.g. `"||"`), the criterion is kept as a single entry with
the raw value substituted — it is never silently dropped. When a criterion
references two or more such params, expansion is skipped and each
raw `|`-including value is substituted in, leaving a single criterion.

### 3. `writes_to` gets no `{param}` substitution

`description` gets trigger-param substitution. `writes_to` does not:
`_write_paths()` (`src/workflow/dispatch.py:213`) consumes `stage.spec.writes_to`
verbatim. A `{param}` there becomes a literal filename with braces in it.

```yaml
# broken — creates a file literally named "report-{profile}.json"
writes_to:
  - outputs/report-{profile}.json

# correct — bare filename
writes_to:
  - outputs/report.json
```

Bare filenames resolve under the workspace `outputs/` directory. A path already
prefixed with `outputs/`, `validation/`, `stages/`, `dispatch/`, or `context/` is used as-is.

## Where to look next

| Path | What |
|---|---|
| `src/workflow/README.md` | module-level architecture and key modules |
| `src/workflow/compiler.py` | topological sort, parallel groups, CLI compilation |
| `src/workflow/dispatch.py` | per-kind agent prompt construction |
| `workflows/` | the checked-in workflows, to read as examples |

Related skills: `/select-workflow` to find the right one, `/write-workflow` to
author a new one, `/validate-workflow` to check it before committing.

# What This Repo Can Do

A guided tour of the capabilities worth knowing about. For setup, see
`getting-started.md`. For the full command surface of any app, prefer the
auto-derived schema over `--help`:

```bash
./bin/mail --agentic --agentic-format yaml --agentic-compact
```

---

## 1. Nothing mutates without asking first

Every command that changes remote state makes you opt in to the mutation.
Planning is read-only and prints a diff; a rehearsal walks the real apply path
and reports what it would do without writing.

The opt-in differs by domain, so check the flag before the first real run. Mail
syncs mutate unless you pass `--dry-run`, while `schedule apply` and
`workflow run` rehearse unless you pass `--apply` or `--execute`. Either way you
can point these tools at a live mailbox or calendar and inspect the blast radius
first.

```bash
# Gmail filters: read-only diff, then rehearsal, then real
./bin/mail filters plan --config filters.yaml
./bin/mail filters sync --config filters.yaml --dry-run
./bin/mail filters sync --config filters.yaml

# Calendar schedules: apply is a dry-run until you pass --apply
./bin/schedule plan --source schedules/classes.csv --out schedule.plan.yaml
./bin/schedule apply --plan schedule.plan.yaml
./bin/schedule apply --plan schedule.plan.yaml --apply
```

Deletions are opt-in on top of that. `--delete-missing` is required before any
sync will remove a filter or label absent from your config, so a truncated YAML
file cannot quietly wipe your rules.

---

## 2. One YAML for Gmail and Outlook

Gmail filters and Outlook rules are different APIs with different data models.
This repo puts a single unified YAML in front of both. Edit one file, derive a
plan per provider, review each diff separately, then apply.

```mermaid
flowchart LR
    Y[filters_unified.yaml] --> D{derive per provider}
    D --> GP[gmail plan]
    D --> OP[outlook plan]
    GP --> GD[gmail dry-run]
    OP --> OD[outlook dry-run]
    GD --> GA[apply to Gmail]
    OD --> OA[apply to Outlook]
```

Start by exporting what already exists. You do not write the YAML from scratch:

```bash
./bin/mail filters export --out gmail_filters.yaml
./bin/mail outlook rules.export --out outlook_rules.yaml
```

Then drive both providers from the unified file. Without `--apply` this plans
only:

```bash
./bin/mail workflows from-unified --config filters_unified.yaml --out-dir out
./bin/mail workflows from-unified --config filters_unified.yaml --out-dir out --apply
```

Restrict to one provider with `--providers gmail` or `--providers outlook`.
The unified config defaults to `~/.config/dancing-bear/filters_unified.yaml`.

Per-provider commands remain available when you want to work one side at a
time. Note the Outlook subcommands are dotted (`rules.plan`, not `rules plan`):

```bash
./bin/mail outlook rules.plan --config filters_unified.yaml
./bin/mail outlook rules.sync --config filters_unified.yaml --dry-run
```

Labels and signatures work the same way: `./bin/mail labels export`,
`labels plan`, `labels sync --dry-run`.

---

## 3. Workflow engine

Dozens of checked-in YAML DAG workflows covering PR review, coverage expansion,
complexity sweeps, CI debugging, and resume tailoring. Stages run in parallel
where the DAG allows, and human gates pause execution for approval before
anything consequential.

```bash
./bin/workflow list                       # authoritative live catalog
./bin/workflow run <file.yaml>            # dry-run by default
./bin/workflow run <file.yaml> --execute --params key=value
```

See `workflow-engine.md` for stage kinds, gates, and authoring.

---

## 4. Every CLI describes itself to agents

All 25 apps emit a machine-readable schema derived from the actual argparse
parser, so it cannot drift from the real CLI the way hand-written docs do.
Agents read the schema instead of guessing at flags.

```bash
./bin/llm inventory --stdout              # how to invoke each app
./bin/telemetry --agentic --agentic-format yaml --agentic-compact
```

Three invocations are non-obvious: `apple-music` and `qlty` use `-assistant`
wrappers, and `resume` goes through `./bin/assistant resume`.

See `why-clis-not-mcp.md` for the reasoning behind this over an MCP server.

---

## 5. Resume tailoring

Extract structured data once from a LinkedIn export or an existing resume,
score it against a specific job posting, then render a DOCX filtered down to
what that posting actually asks for. The alignment report is a real artifact
you can inspect: it tells you which keywords matched before you render.

```mermaid
flowchart LR
    L[LinkedIn HTML] --> E[extract]
    R[existing resume] --> E
    E --> U[unified candidate data]
    J[job posting YAML] --> A[align]
    U --> A
    A --> AL[alignment report]
    U --> RN[render]
    AL --> RN
    RN --> DX[tailored DOCX]
```

```bash
# Extract accepts txt/md/html/docx/pdf from either source
./bin/assistant resume extract --linkedin profile.html --out candidate.yaml

# Score against a posting
./bin/assistant resume align --data candidate.yaml --job job.yaml --out alignment.json

# Render everything, or render tailored
./bin/assistant resume render --data candidate.yaml --template template.yaml --out resume.docx
./bin/assistant resume render --data candidate.yaml --template template.yaml \
  --filter-skills-alignment alignment.json \
  --filter-exp-alignment alignment.json \
  --out tailored_resume.docx
```

`align` can also write tailored data directly with `--tailored`, capped by
`--max-bullets` and `--min-exp-score`.

---

## 6. Telemetry on your own Claude Code usage

Reads local session transcripts and reports cost and token consumption by
agent or by day. Useful for finding which workflows are expensive.

```bash
./bin/telemetry cost --since 7d --group-by agent
./bin/telemetry sessions --since 7d
./bin/telemetry summary
```

Windows are `--since 7d` / `24h`, not a day count. `--format` takes
`table|json` on `sessions`; check `--help` for the per-subcommand set, which
varies. (This CLI was Click-based until #341 ported it to argparse — it now
parses flags like every other app here.)

There is a live TUI behind an optional extra:

```bash
pip install -e '.[tui]'
./bin/telemetry live
```

---

## 7. Charts and diagrams

Charts render time-series PNGs from a JSON contract. Diagrams generate Mermaid
from YAML specs, including pie charts built straight from telemetry data.

```bash
./bin/charts render --input spec.json --output chart.png
./bin/charts grid --config grid.yaml --output grid.png

./bin/diagrams from-yaml --input spec.yaml
./bin/diagrams validate --input diagram.mmd
./bin/diagrams telemetry cost-pie
```

Charts need matplotlib (`pip install matplotlib`). The diagram subcommands that
touch rendering — `render`, `validate`, `embed` — need the Mermaid CLI
(`npm install -g @mermaid-js/mermaid-cli`). `from-yaml` emits Mermaid text and
needs neither.

---

## 8. WhatsApp search, export and summaries on your own machine

Queries the local `ChatStorage.sqlite` that the macOS WhatsApp app already
maintains. No API and no account linking. macOS only. The only network call is
`summarize`, whose worker job posts the transcript to the Ollama host in
`$QWEN_OLLAMA_HOST` (local by default); `--no-llm` sends nothing.

```bash
./bin/whatsapp search --contains invoice --limit 20
./bin/whatsapp search --contact 'Teacher' --since-days 30 --json
./bin/whatsapp threads --limit 20
./bin/whatsapp export --chat Family --since 7d --dry-run
./bin/whatsapp attachments --chat Family --since 7d
./bin/whatsapp summarize --chat Family --since 7d --no-llm
```

`--contains` repeats; combine terms with `--any` (default) or `--all`, and
narrow direction with `--from-me` / `--from-them`. `export`, `attachments` and
`summarize` write only locally: `export` has `--dry-run`/`--overwrite`,
`attachments` plans by default and copies only with `--extract-to DIR --apply`,
`summarize` has `--dry-run`/`--no-llm` and falls back to stats when Ollama is down.

---

## 9. iOS home screen layout

Export the layout off a device, plan a reorganization as YAML, and review a
checklist before touching anything. Analysis subcommands flag unused apps and
suggest folder groupings.

```bash
./bin/phone export-device --out ios.IconState.yaml
./bin/phone plan --layout ios.IconState.yaml --out ios.plan.yaml
./bin/phone analyze --layout ios.IconState.yaml --format text
./bin/phone checklist --plan ios.plan.yaml
```

---

## 10. PDF output

Two ways to write PDFs today:

- **DOCX → PDF.** `resume export-pdf` converts a rendered resume through
  LibreOffice and checks that the PDF actually exists before reporting success.
- **Fill AcroForm templates.** `core/pdf_forms.py` fills text fields and
  checkboxes on government and insurance forms. It sizes each field's font from a
  caller-supplied table (the `forms` spec supplies it), ticks one box of a Yes/No pair without ticking the other, and
  raises when a field name matches no widget.

```bash
./bin/assistant resume export-pdf --docx resume.docx --out resume.pdf
# pdf_forms needs PyMuPDF from the [pdf] extra; make venv installs it
```

Spec-driven form filling is `./bin/forms` (inspect, preflight, validate, build from a form spec). `receipts` is planned; its build workflow is in
`workflows/code/*-domain-build.yaml`.

---

## 11. Local model patches (qwen)

A local Ollama model (`qwen2.5-coder:14b` by default) writes code patches
through the worker queue, with no API calls. The model returns
SEARCH/REPLACE edit blocks, the diff is built locally and checked with
`git apply --check`, and nothing is ever applied for you.

```bash
./bin/qwen patch --files src/foo.py --instruction "add type hints" --explain  # guards only, no model
./bin/qwen patch --files src/foo.py --instruction "add type hints"
./bin/qwen --apply <job-id>      # prints the git apply command
./bin/qwen pin-model --check     # running model matches the recorded digest?
```

`workflows/code/qwen-local-handler.yaml` installs the stack;
`workflows/code/qwen-admin.yaml` checks health, queue lanes and disk use.

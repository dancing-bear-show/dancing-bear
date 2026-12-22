# Repository Agent Hints

This repository hosts personal assistants (mail, calendar, schedule, phone, resume, whatsapp,
wifi, desk, apple_music, maker, charts, diagrams, slides, sheets, qlty, workflow, worker,
telemetry, agent-helpers, claims, forms).

## Quick Start for Agents

1. Read `.llm/CONTEXT.md` for system overview and rules
2. Use `.llm/PATTERNS.md` for copy-paste templates
3. Generate the domain map on demand: `./bin/llm domain-map --stdout` (CLI tree + module
   locations; it is not a checked-in file)
4. See `.llm/COMMANDS.md` for curated command reference

## Agentic Schemas (prefer over --help)

```bash
./bin/mail --agentic --agentic-format yaml --agentic-compact
./bin/llm agentic --stdout
./bin/llm domain-map --stdout
```

All 20 CLIApp-based apps support `--agentic`. `./bin/llm inventory --stdout` prints the exact invocation for each — `./bin/<app>` is wrong for three of them. `bin/qwen` is a standalone helper and does not have `--agentic`.

## Key Rules

- Python 3.11; keep modules dependency-light
- Prefer wrapper executables (`./bin/mail`) over `python -m`
- Use profiles in `~/.config/credentials.ini`; avoid passing tokens on CLI
- Keep public CLI stable; add new commands, don't break existing ones
- Never commit credentials or tokens

## Architecture

21 packages under `src/`:
```
mail/              Gmail/Outlook providers, CLI wiring
calendars/         Outlook calendar CLI + Gmail scans
schedule/          plan/apply calendar schedules
resume/            extract/summarize/render resumes; export-pdf via LibreOffice
phone/             iOS layout tooling
whatsapp/          local-only ChatStorage search, threads, export, attachments, summarize
wifi/              diagnostics
desk/              macOS filesystem tidying
apple_music/       Apple Music API
maker/             utility generators
charts/            time-series chart rendering
diagrams/          Mermaid diagram generation
slides/            PowerPoint deck generation from YAML
sheets/            styled .xlsx generation from YAML
qlty/              qlty scan/triage wrapper
github_assistant/  GitHub porcelain over core.github
memory/            Claude auto-memory list/validate/consolidate/export
agent_helpers/     agent-facing checks (tests, validators, patch analysis)
monitor_poll/      poll a condition until it resolves or times out
drive/             Google Drive upload (no conversion by default), mkdir, share, list
forms/             AcroForm PDF fill toolkit (inspect, preflight, validate, build)
claims/            insurance statement reconciliation (receipts vs statements, caps)
workflow/          YAML DAG engine (28 subcommands)
worker/            background job queue and daemon; qwen_patch and chat_summarize job types (Ollama)
telemetry/         Claude Code session telemetry
core/              shared helpers and CLI framework; pdf_forms (AcroForm fill, [pdf] extra)
bin/               entry wrappers (see bin/_wrappers.yaml); bin/qwen standalone helper
.llm/              LLM context, flows, capsules
config/            YAML inputs (source of truth)
```

Generated output lands outside the checkout (`src/core/paths.py`): `--out-dir`, else
`$DANCING_BEAR_DATA_HOME`, else `$XDG_DATA_HOME/dancing-bear`, else `~/.local/share/dancing-bear`.

## Testing

```bash
make test
# or: ./bin/py -m unittest discover -s tests
```

Never run bare `python3 -m unittest` in a worktree — an inherited `PYTHONPATH` silently
resolves imports to the main checkout and produces false greens. Use `make check-env` to
verify your environment.

## Per-Module Context

Look for `AGENTS.md` files in subdirectories for domain-specific instructions:
- `src/mail/AGENTS.md`
- `src/calendars/AGENTS.md`
- `src/phone/AGENTS.md`

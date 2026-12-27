# Telemetry

Claude Code session analysis: cost tracking, token usage, session browsing, transcript parsing, and OTEL integration. Entry point: `./bin/telemetry`.

Supports `--agentic`: `./bin/telemetry --agentic --agentic-format yaml --agentic-compact`.

`telemetry live` needs Textual, which is an optional extra:

```bash
pip install -e ".[tui]"     # or ".[dev]", which includes it
```

Every other command — including `stats` and `summary` — renders via Rich and
works without it.

## Key Commands

```bash
./bin/telemetry cost --since 7d             # per-agent or per-day cost breakdown
./bin/telemetry cost-breakdown --since 7d   # alias for cost
./bin/telemetry sessions --limit 20         # list sessions with cost and token breakdown
./bin/telemetry agents                      # per-agent token and cost breakdown
./bin/telemetry history                     # recent sessions in a Rich table
./bin/telemetry blame --by tool|repo|workflow  # attribute calls/cost (read-only)
./bin/telemetry tips --limit 5              # top waste-reduction tips (read-only)
./bin/telemetry compare --by period|model   # window/model comparison (read-only)
./bin/telemetry live                        # live TUI dashboard (needs [tui] extra)
./bin/telemetry stats                       # compact real-time session metrics
./bin/telemetry summary                     # one-shot session summary
./bin/telemetry parse-transcripts           # pre-parse JSONL transcripts to structured JSON
./bin/telemetry rules                       # manage telemetry classification rules
./bin/telemetry otel cost                   # OTEL cost scan
./bin/telemetry otel compare <a> <b>        # cross-session comparison
./bin/telemetry otel inspect                # inspect OTEL data
./bin/telemetry otel anomalies              # anomaly detection
./bin/telemetry otel health                 # data health check
./bin/telemetry otel clusters               # session clustering
./bin/telemetry otel prune                  # prune old OTEL data
./bin/telemetry otel size                   # OTEL data size report
```

Notes on `blame` / `tips` / `compare`:
- `blame` attributes only billed API calls that contain tool_use blocks; `compare` totals every billed call, so text-only calls appear in `compare` but not in `blame`.
- Repo path decoding is lossy; `.claude/worktrees/<name>` dirs fold into the parent repo.
- `tool_use` events without a message key are not deduplicated.
- Stage agents in subagent transcripts land in `(none)` for `--by workflow`.
- `transcript_billing.billable_events` vs `get_windowed_totals`/`transcript_billing.unbilled_part` may differ when output grows across copies.
- `--days` (blame/tips/compare/history) vs `--since` (sessions/agents/cost-breakdown).
- Top-level `compare` is transcript-based; `otel compare` is session-vs-session.

The OTLP collector runs in Docker (Colima or Docker Desktop) and is managed by a
standalone script, not the telemetry CLI:
```bash
./bin/bootstrap-otel           # start the Docker collector
./bin/bootstrap-otel --check   # status
./bin/bootstrap-otel --stop    # stop
```

## Architecture

```mermaid
---
title: Telemetry — data sources and command routing
---
flowchart TB
    bin["./bin/telemetry"]
    cli_main["cli.py → cli_sessions.py\n(argparse CLIApp)"]
    subgraph cmds["CLI Commands"]
        c_cost["cost / cost-breakdown\nagents / sessions / history"]
        c_live["live / stats / summary\n(Textual TUI)"]
        c_otel["otel subgroup\n(cost/compare/inspect/anomalies\nhealth/clusters/prune/size)"]
    end
    subgraph data["Data Layer"]
        transcript["providers/transcript.py\nTranscriptProvider"]
        projects["~/.claude/projects/\nsession JSONL transcripts"]
        reader["otel/reader.py\nOTLPDataDir"]
        files["~/.config/otel/\nmetrics.jsonl / events.jsonl / spans.jsonl"]
        analytics["otel/analytics/\ncost.py / compare.py\nanomaly.py / clustering.py"]
    end
    ccpulse["ccpulse_reader.py\n(Claude Code pulse)"]
    menubar["menubar.py\nmacOS menu bar"]

    bin --> cli_main
    cli_main --> cmds
    c_cost --> transcript
    c_live --> transcript
    transcript --> projects
    c_otel --> analytics
    analytics --> reader
    reader --> files
    ccpulse --> files
    menubar --> transcript
```

## Key Modules

- `cli.py` — thin shim; imports from `cli_sessions.py` and `cli_formatters.py`
- `cli_sessions.py` — argparse `CLIApp`; all top-level subcommands
- `cli_formatters.py` — pure formatting helpers; no I/O side effects
- `_cli_sessions.py`, `_cli_agents.py` — subcommand implementations
- `providers/transcript.py` — `TranscriptProvider`; parses Claude Code JSONL under `~/.claude/projects`
- `providers/transcript_billing.py` — billing dedup: `billable_events`, `unbilled_part`, `accumulate_windowed_event`
- `parser.py`, `_transcript_record_parser.py` — transcript record parsing
- `parse_transcripts.py` / `parse_transcripts_io.py` / `parse_transcripts_emit.py` — `parse-transcripts` command
- `pricing.py` — the shared model price table and cost helpers (`compute_cost`, `compute_raw_cost`); OTel `get_model_performance` and prompt metrics still use a legacy formula (deferred)
- `classify.py`, `rules.py` — session classification rules
- `blame.py` — per-agent cost attribution
- `otel/reader.py` — `OTLPDataDir`; locates `~/.config/otel/` files
- `otel/cli/cost.py` — `CostScanProcessor` / `CostScanProducer` for `telemetry otel cost`
- `otel/analytics/cost.py` — `get_all_costs`, `get_daily_costs`, `get_model_performance`
- `otel/analytics/compare.py`, `anomaly.py`, `clustering.py` — cross-session analysis
- `collector.py` (package root, not `otel/`) — `CollectorReadProcessor`; manages the docker-compose OTLP collector lifecycle
- `ccpulse_reader.py` — reads Claude Code pulse data into OTEL files
- `menubar.py` and `_menubar_*.py` — macOS menu bar status display
- `tui/` — Textual TUI components for `live` / `stats` / `summary`

## Tests

`tests/telemetry_tests/`

# WhatsApp Assistant

## Overview

Local-only CLI to search, list, export, extract attachments from and summarize ChatStorage chats. Entry point: `./bin/whatsapp`. The database is opened read-only; writes go only under `core.paths.output_dir('whatsapp')` or an explicit `--extract-to` DIR.

## Architecture

```mermaid
---
title: WhatsApp Search Pipeline
---
flowchart LR
    cli["./bin/whatsapp search"]
    req["SearchRequest\n(contains, contact, from_me,\nsince_days, limit, output_format)"]
    proc["SearchProcessor\n(SafeProcessor)\npipeline.py"]
    search["search_messages()\nsearch.py\nMessageQuery → sqlite3"]
    db["ChatStorage.sqlite\n~/Library/Group Containers/\ngroup.net.whatsapp.WhatsApp.shared/"]
    result["SearchResult\n(rows, output_format)"]
    prod["SearchProducer\n(BaseProducer)\npipeline.py"]
    out["stdout\n(text table or JSON)"]

    cli --> req
    req --> proc
    proc --> search
    search --> db
    db --> search
    search --> result
    result --> prod
    prod --> out
```

## Key Commands

- Search messages: `./bin/whatsapp search --contains "keyword" --limit 50`
- JSON output: `./bin/whatsapp search --contains "keyword" --json`
- List chats: `./bin/whatsapp threads --limit 20 [--format json|table|csv|yaml]`
- Export a chat: `./bin/whatsapp export --chat NAME --since 7d [--format md|json|csv] [--dry-run] [--overwrite]` (file name carries the UTC window, e.g. `alice_1_20240101T000000Z_all.md`; a relative bound such as `7d` is labelled to whole seconds; `--dry-run` on an existing file reports `exists: true` instead of failing; csv cells starting with `= + - @` get a leading `'` so spreadsheets do not evaluate message text)
- Attachments: `./bin/whatsapp attachments --chat NAME --since 7d [--extract-to DIR [--apply]]` (plan unless `--apply`; copy-only, never moves or deletes). With `--extract-to`, json/yaml emit one mapping `{attachments: [...], extraction: [...]}` and csv emits the extraction rows only (they carry `message_id`); without it, one list of attachment rows
- Summarize: `./bin/whatsapp summarize --chat NAME --since 7d [--no-llm] [--dry-run]`

`--since` is required for `attachments` and `summarize`. `--since`/`--until` are UTC: ISO date/datetime or relative `h`/`d`/`w`; `--until` is exclusive. All output timestamps are UTC (`search` rows stay local time). Chat matching is 1:1 chats only; group participants are not resolved: if a group chat is selected, every incoming message is attributed to the group name (exports, summary transcripts, `participants`), not to the individual sender.

`summarize` enqueues a `chat_summarize` worker job (payload is a reference: db path, chat id, resolved window, model; no message text). If Ollama is unreachable, the window has no messages (`reason: no-messages`) or `--no-llm` is set it prints deterministic stats instead (exit 0). Read the result path with `./bin/worker show <job_id>`; the CLI does not predict it. The job carries the Ollama endpoint it was planned against (no credentials); a worker running with a different `$QWEN_OLLAMA_HOST` rejects it with `terminal-ollama-endpoint-mismatch` instead of sending the transcript. The job posts the transcript to the Ollama host in `$QWEN_OLLAMA_HOST`; it is local by default, and nothing checks that it is, so point it only at a host you trust.

`attachments` assumes the media table `ZWAMEDIAITEM` (`ZMESSAGE`, `ZMEDIALOCALPATH`, optional `ZFILESIZE`); this schema is unverified and is detected at runtime. Media paths resolve against `--media-root` (default: the `Message/` directory beside the database, as WhatsApp stores them). A missing table or column exits 2. Extraction pins the media root and destination, refuses symlinks in any source component (`refused-escape`), streams in bounded chunks and publishes a finished temp file create-only (hard link, or a checked rename on exFAT/FAT/SMB mounts without links; a process killed mid-copy can leave `.publish-*.partial` in the destination, safe to delete); a listing cut off by `--limit` prints a warning on stderr.

A `ChatStorage.sqlite` that is locked while WhatsApp writes makes the job retry (`chat-db-busy`) instead of failing as `terminal-chat-unreadable`.

`summaries/` and `exports/` under `output_dir('whatsapp')` are never pruned automatically (outside the worker purge scope); remove them by hand.

## Key Modules

- `cli/main.py` — command dispatch; `cmd_search` builds `SearchRequest` with `OutputFormat`
- `pipeline.py` — Request/Processor/Producer triples: `Search*`, `ListThreads*`, `ExportChat*`, `ListAttachments*`, `SummarizeChat*`
- `search.py` — `search_messages()`, `resolve_db_path`, `open_readonly` (closing context manager), Apple-epoch converters; raises `NotFoundError` on missing DB
- `common.py` — `SENDER_ME`/`SENDER_THEM`, `utc_iso` shared by threads, attachments, summarize
- `timewindow.py` — `parse_time_window` -> `TimeWindow` (UTC, Apple epoch)
- `threads.py` — `list_threads`, `resolve_chat`, `load_messages` (`TranscriptRow`, UTC)
- `export.py` — `run_export` (md/json/csv, create-only unless `--overwrite`)
- `attachments.py` — `run_attachments`, copy-only extraction
- `summarize.py` — `compute_stats`, `run_summarize`, prompt/summary helpers used by `worker/qwen/chat_summarize.py`

## Pipeline Pattern

- Commands route through `SafeProcessor`/`BaseProducer` — see `core/pipeline.py`.
- `SearchRequest.output_format: OutputFormat` (replaces removed `emit_json` field).
- `SearchProducer` injects `OutputWriter`; output format driven by `OutputFormat`.
- Missing DB raises `NotFoundError` (from `core.cli_errors`).

## Tests

- `tests/whatsapp_tests/`

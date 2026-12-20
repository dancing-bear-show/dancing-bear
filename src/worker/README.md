# Worker

Background job queue and daemon for deferred CLI tasks. Entry point: `./bin/worker`.

Supports `--agentic`: `./bin/worker --agentic --agentic-format yaml --agentic-compact`.

## Key Commands

```bash
./bin/worker enqueue --type run_cli --payload-json '{"cmd":["mail","labels","list"]}'
./bin/worker enqueue --type run_shell --payload-json '{"script":"..."}'
./bin/worker enqueue --type workflow_stage --payload-json '{...}'
./bin/worker daemon                  # run poll loop (default interval: 5s); drains and requeues running jobs on shutdown
./bin/worker run-once                # process up to N pending jobs once
./bin/worker list                    # show queue counts
./bin/worker status                  # detailed queue and worker summary
./bin/worker show <job-id>           # show job JSON
./bin/worker retry <job-id>          # requeue a single error job
./bin/worker requeue-errors          # move all error/ jobs back to pending/
./bin/worker purge                   # delete old done/error jobs (default --folders done,error)
./bin/worker purge --folders qwen-responses  # prune saved qwen responses (opt-in)
```

Job types: `run_cli` (allowlisted `./bin/` command), `run_shell` (allowlisted shell script), `workflow_stage` (workflow engine stage), `qwen_patch` (local Ollama-backed code-patch generation), `chat_summarize` (local Ollama-backed WhatsApp chat summary; enqueued by `./bin/whatsapp summarize`). `worker enqueue --type` choices come from `sorted(HANDLERS)`, so its agentic schema lists `chat_summarize` with no worker code change.

### qwen_patch job type

Enqueue via `./bin/qwen`; do not call `worker enqueue` directly for this type.

```bash
# Enqueue a patch job (Ollama must be running)
./bin/qwen patch --files src/foo.py src/bar.py --instruction "add type hints"
./bin/qwen patch --files src/foo.py --instruction "..." --model qwen2.5-coder:7b
./bin/qwen patch --files src/foo.py --instruction "..." --explain  # dry-run: run guards, skip model call

# After the job completes, print the git apply command for the stored patch
./bin/qwen --apply <job-id>          # prints: git apply <patch-file-path>

# Record or verify the pinned model digest
./bin/qwen pin-model                  # record running model digest
./bin/qwen pin-model --check          # compare recorded vs running; no write
```

Default model: `qwen2.5-coder:14b`. Patches are written to `core.paths.output_dir("qwen") / "patches"`. The handler never applies the patch — `--apply` only prints the `git apply` command for the caller to run.

Build/install workflow: `workflows/code/qwen-local-handler.yaml`. Day-to-day administration: `workflows/code/qwen-admin.yaml`. Minimal worked example: `workflows/demo/qwen-job-type.yaml`.

## Architecture

```mermaid
---
title: Worker — enqueue to dispatch flow
---
sequenceDiagram
    participant CLI as ./bin/worker enqueue
    participant Q as queue_ops.py
    participant FS as pending/ (JSON file)
    participant D as DaemonRunner
    participant P as job_processing.py
    participant H as handlers.py
    participant Out as done/ or error/

    CLI->>Q: enqueue(job)
    Q->>FS: atomic_write_json (write-to-temp + rename)
    D->>FS: poll pending/
    FS->>D: claim → rename to processing/
    D->>P: JobSafeProcessor._process_safe(JobRequest)
    P->>H: REGISTRY[job.type](job)
    H->>P: (success, result)
    P->>Out: rename to done/ or error/
    P->>Out: JobResultProducer → OutputWriter
```

Jobs are file-based JSON under `QUEUE_ROOT`. Atomicity is via write-to-temp + rename. The daemon polls `pending/`, moves to `processing/` on claim, then to `done/` or `error/` on completion. `--max-inflight` caps concurrent processing jobs.

## Key Modules

- `cli.py` — CLIApp-based dispatch; `main()` calls `app.run()`, which catches `CLIError`, `KeyboardInterrupt`, and other exceptions via `handle_error()`
- `commands.py` — `EnqueueCommand`, `ListCommand`, `StatusCommand`, `ShowCommand`, `RequeueErrorsCommand`, `RetryCommand`, `PurgeCommand`
- `job_processing.py` — `JobSafeProcessor(SafeProcessor)`, `JobResultProducer(BaseProducer)`, `WorkerConfig`, `JobContext`, `JobRequest`, `JobResult`, `JobProcessor`
- `job_runtime.py` — `DaemonRunner` poll loop
- `daemon_support.py` — unrun-claim release, startup recovery, capacity probes, stop-signal handling
- `handlers.py` — `handle_run_cli`, `handle_run_shell`, `handle_workflow_stage`; `REGISTRY["qwen_patch"] = handle_qwen_patch`; `REGISTRY["chat_summarize"] = handle_chat_summarize` (`qwen/chat_summarize.py`); allowlist enforced in `_is_allowed_bin` / `_shell_allowlist`
- `qwen/` — package; `qwen/handler.py` has `handle_qwen_patch` (see `qwen/__init__.py` for the module map): SEARCH/REPLACE edit blocks, local difflib diff, `git apply --check`, never applies; memory precheck; `terminal-*` outcome strings
- `qwen_edits.py` — parse SEARCH/REPLACE blocks, apply to file contents in memory, build unified diff
- `qwen_telemetry.py` — telemetry for qwen job runs
- `queue_ops.py` — `QUEUE_ROOT`, `Job`, `enqueue`, listings, the transition lock
- `queue_transitions.py` — `start_processing`, `finish`, `retry`, `requeue_processing`, staged-requeue recovery
- `queue_publish.py` — staging and no-clobber publishing to `pending/`
- `queue_shutdown.py` — shutdown-timeout markers and their startup recovery
- `queue_maintenance.py` — stale-job reaping, `effective_job_timeout`, `requeue_error`, `purge`
- `queue.py` — queue directory layout and path resolution
- `queue_metrics.py` — throughput and performance metrics
- `_helpers.py` — `atomic_write_json`, `safe_load_json`, `get_worker_state_dir`, `log_perf_jsonl`

## Tests

`tests/worker_tests/`

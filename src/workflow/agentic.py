"""Agentic capsule for the workflow CLI."""

from __future__ import annotations


def build_agentic_capsule() -> str:
    """Return the human/LLM-readable agentic capsule text for workflow."""
    lines: list[str] = []
    lines.append("agentic: workflow")
    lines.append(
        "purpose: YAML DAG workflow engine — parse, compile, run, lint, and manage workflows"
    )
    lines.append("commands:")
    lines.append("  - run: ./bin/workflow run <file.yaml> --params k=v")
    lines.append("  - list: ./bin/workflow list")
    lines.append("  - lint: ./bin/workflow lint <file.yaml>")
    lines.append("  - parse: ./bin/workflow parse <file.yaml>")
    lines.append("  - compile: ./bin/workflow compile <file.yaml>")
    lines.append("  - status: ./bin/workflow status <workspace-dir>")
    lines.append("  - init-workspace: ./bin/workflow init-workspace <file.yaml>")
    lines.append(
        "  - render-dispatch: ./bin/workflow render-dispatch <workspace-dir> "
        "[--stage NAME ...] [--format json]"
    )
    lines.append("  - resume: ./bin/workflow resume <workspace-dir>")
    lines.append(
        "  - set-state: ./bin/workflow set-state <workspace-dir> <stage> "
        "[--status success] [--data '{json}'] [--stage-index N] [--note T]"
    )
    lines.append(
        "  - seed-pr-lifecycle: ./bin/workflow seed-pr-lifecycle <workspace-dir> <prefix> "
        "--pr N [--url U] [--note T] [--fragment PATH]"
    )
    lines.append("  - validate-fragment: ./bin/workflow validate-fragment <fragment.yaml>")
    lines.append(
        "  - check-params: ./bin/workflow check-params <workspace>/manifest.json "
        "--check 'name=regex' [--top-level] [--print name]"
    )
    lines.append(
        "  - parse-overview: ./bin/workflow parse-overview <workspace>/outputs/threads.json "
        "[--pr N] [--out <workspace>/outputs/review-overview.json] [--all-claude-reviews]"
    )
    lines.append("  - check-paths: ./bin/workflow check-paths <path> [<path> ...]")
    lines.append(
        "  - select-concerns: ./bin/workflow select-concerns [--paths p1 p2 ...] "
        "[--paths-file FILE] [--task-type T] [--format json]"
    )
    lines.append(
        "  - check-fix-index: ./bin/workflow check-fix-index <workspace>/outputs/fix-index.json"
    )
    lines.append(
        "  - thread-fingerprints: ./bin/workflow thread-fingerprints <workspace>/outputs/threads.json"
    )
    lines.append(
        "  - check-thread-ids: ./bin/workflow check-thread-ids <workspace>/outputs/threads.json "
        "<workspace>/outputs/triage.json [--repair]"
    )
    lines.append(
        "  - aggregate-fix-results: ./bin/workflow aggregate-fix-results "
        "<workspace>/outputs/fix-index.json <workspace>/outputs/fixes <workspace>/outputs/fix-results.json"
    )
    lines.append(
        "  - snapshot-dirty: ./bin/workflow snapshot-dirty <workspace>/outputs/dirty-baseline.json"
    )
    lines.append(
        "  - check-unlisted: ./bin/workflow check-unlisted <workspace>/outputs/dirty-baseline.json "
        "<workspace>/outputs/fix-results.json"
    )
    lines.append(
        "  - review-rounds: ./bin/workflow review-rounds --prs 391,406 --out-dir <dir> "
        "[--min-threads N]  OR  --recent 20 --out-dir <dir> [--min-threads 15]"
    )
    lines.append(
        "  - count-sweep: ./bin/workflow count-sweep --pattern='<regex>' --path='<p>' [--path='<p>' ...]"
    )
    lines.append("  - count-blocking: ./bin/workflow count-blocking PATH_TO_sweep-findings.json")
    lines.append(
        "  - merge-fix-results: ./bin/workflow merge-fix-results "
        "<workspace>/outputs/fix-results.json <workspace>/outputs/refix-results.json "
        "<workspace>/outputs/fix-results-merged.json"
    )
    lines.append(
        "  - sweep-record.write: ./bin/workflow sweep-record write --head <sha40> --workspace <dir>"
    )
    lines.append(
        "  - sweep-record.waive: ./bin/workflow sweep-record waive --head <sha40> --reason '<text>'"
    )
    lines.append("  - sweep-record.check: ./bin/workflow sweep-record check --head <sha40>")
    lines.append(
        "  - fleet.run: ./bin/workflow fleet run <file.yaml> --fan-over items:a,b "
        "--fan-param 'k={item}' [--param k=v] [--batch-size N] [--force-items a,b] "
        "[--base-dir DIR] [--dry-run]"
    )
    lines.append("  - fleet.status: ./bin/workflow fleet status <file.yaml> [--filter STATUS]")
    lines.append(
        "  - fleet.reset: ./bin/workflow fleet reset <file.yaml> [--filter STATUS] [--items a,b]"
    )
    lines.append("  - fleet.report: ./bin/workflow fleet report <file.yaml> [--filter STATUS]")
    lines.append(
        "  - fleet.mark: ./bin/workflow fleet mark <file.yaml> <item> <running/done/failed/skipped> "
        "[--workspace DIR] [--error MSG] [--force]"
    )
    lines.append("notes:")
    lines.append("  - ./bin/workflow list is the authoritative live catalog of available workflows")
    lines.append(
        "  - review-rounds: a round is a distinct commit OID with a Copilot review (other bots "
        "are counted as other_bot_reviews, never rounds); each thread gets a round by its first "
        "comment's originalCommit.oid; writes pr<N>.json (rounds + threads with line and "
        "original_line) and summary.json (per-PR stats sorted by threads desc); --recent N = "
        "the N most recent PRs by number, any state, 1-200, count-checked; --min-threads "
        "defaults to 15 for --recent and 0 for --prs; exactly one of --prs/--recent; exit 1 "
        "on bad args, API failure or truncation"
    )
    lines.append(
        "  - sweep-record: record at <git common dir>/dancing-bear/concern-sweeps/<sha>.json, "
        "shared by all worktrees; write needs --head == HEAD == outputs/pr-context.json commit_id, "
        "outputs/concern-sweep-index.json covering every guide select-concerns picks for "
        "outputs/changed-files.txt, and outputs/consolidated.json with a findings list, "
        "a guides_read list covering the index, and finding concern_ids defined in those guides; "
        "exit 2 refused; check "
        "exits 0 found (prints mode), 1 none, 2 bad sha; the PR-create hook requires one"
    )
    lines.append(
        "  - fleet: ledger at <data-home>/workflow-fleet/<slug>/ledger.json; --fan-over items:a,b or file:<path>; run inits one "
        "workspace per batch item and marks it running (it never executes stages); run each with "
        "/workflow, then fleet mark; a failed item is retried in its old workspace, reset starts "
        "fresh; mark done exits 1 while the workspace has stages left unless --force"
    )
    lines.append("  - file arguments are positional (./bin/workflow run <file>), not --input")
    lines.append("  - --params accepts k=v pairs; repeat for multiple params")
    lines.append("  - resume exits 0 if all stages done, exits 2 if stages remain")
    lines.append(
        "  - render-dispatch writes dispatch/<NNN>-<stage>.json and .prompt.md (and nothing "
        "else) for a workspace from init-workspace; it is how to render agent prompts. Never "
        "use run --execute for that: it stubs outputs and marks agent stages success. "
        "exit 1 on a bad workspace/manifest, compile error, unknown --stage, or a "
        "workflow whose stages changed since init-workspace (plan.json mismatch)"
    )
    lines.append(
        "  - set-state / seed-pr-lifecycle: stuck-run recovery; write stage markers for work "
        "done outside the orchestrator (index = max+1, so they supersede older markers); "
        "stage must be in plan.json; exit 1 on unknown workspace/stage, bad name or --data"
    )
    lines.append(
        "  - check-params validates trigger params as JSON data (exit 0 pass, 1 fail); "
        "--print writes one value to stdout only if every --check passed, so a stage "
        "can capture it with HOST=$(...) instead of interpolating the raw param; "
        "--top-level reads fields from the document root, for stage outputs such as "
        "handler.json rather than the manifest's trigger_params"
    )
    lines.append(
        "  - check-fix-index / check-thread-ids are review-fix-threads gates (exit 0 pass, "
        "1 fail); failures go to stderr naming entries by position, never echoing a value; "
        "check-thread-ids --repair rewrites triage.json coordinates from the fetch and records "
        "_id_repairs, every other mismatch halts"
    )
    lines.append(
        "  - thread-fingerprints prints JSON [{index, thread_id, database_id, body_fingerprint}]; "
        "the fingerprint is the one tested sha256 every stage must use"
    )
    lines.append(
        "  - check-fix-index requires every fix-index entry's id unique and file_id unique and "
        "matching [A-Za-z0-9][A-Za-z0-9._-]{0,199}; no file owned by two items (path or "
        "extra_paths, symlinks resolved, case folded); every extra path shell-safe and not "
        "protected; no path resolving via symlink outside the checkout or into a protected path"
    )
    lines.append(
        "  - aggregate-fix-results credits fixes/<file_id>.json only if the stem is an expected "
        "file_id and its in-file id and thread_id equal that entry's; anything else is a "
        "key_mismatch and its finding is missing (missing_results lists ids). Exit 0 once "
        "written, 1 (nothing written) on a bad index"
    )
    lines.append(
        "  - parse-overview emits Copilot overview findings (linked and unlinked, each with id "
        "and file_id) plus the newest @claude review split into claude:<comment>:<n> findings "
        "(--all-claude-reviews instead emits every finished @claude review's findings as comment objects); "
        "check-paths exits 1 printing REFUSED for any path that escapes the repo "
        "or is protected"
    )
    lines.append(
        "  - select-concerns emits the concern guides for given file paths and task_type; "
        "--format json returns {guides:[...], matched:{guide:[reasons]}}; "
        "rules live in concerns/selection.yaml"
    )
    lines.append(
        "  - check-unlisted exits 1 printing UNLISTED for every path changed since the "
        "snapshot-dirty baseline (new, content-changed, reverted, or committed since the "
        "baseline HEAD) that fix-results files_changed omits; fails closed on unreadable "
        "input, a failed git call, a baseline with no head, or a baseline whose sha256 "
        "differs from dirty_baseline_sha256 in the sibling pr-context.json"
    )
    return "\n".join(lines)


def emit_agentic_context(_fmt: str = "text", _compact: bool = False) -> int:
    """Emit agentic capsule. Format/compact params for API consistency."""
    print(build_agentic_capsule())
    return 0

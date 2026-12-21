---
applyTo: "src/**/*.py,bin/**/*.py,.claude/**/*.py,configs/**/*.py"
---
# Python review concerns

Source of truth: `concerns/{correctness,security,patterns,reuse,complexity,collateral-damage,fix-regressions}.md`. Where this file and a guide disagree, the guide wins. Bullets marked (repo rule) come from CLAUDE.md, not a guide.

## Security (blocking)
- No token, password or secret in logs, exceptions or output; mask before emit, because masking after emission is not a fix (`credential-logging`, `credential-timing-window`). Do not print a prefix or suffix slice of a secret (repo rule).
- No `shell=True`, `os.system`, `eval`, `exec` on external input. A user value that can start with `-` or name a ref needs `--` or validation (`argv-unvalidated-ref-or-option-injection`).
- `# nosec` / `# NOSONAR` rationale must match what the code does (`nosec-rationale-accuracy`). `# noqa:` takes ruff codes only (repo rule).
- `subprocess.run/check_output/call` need `timeout=`. For `Popen`, bound `communicate`/`wait`; documented detached daemons are fine.
- Filenames from external data are sanitized against traversal; URIs in output use a safe scheme.

## Correctness
- Silent failure: wrong exit code, error printed to stdout, domain exception not a `CLIError` subtype, or `sys.exit()` at a CLI boundary instead of raising `CLIError`.
- `except Exception` that swallows (pass, continue, sentinel return) needs `# nosec B110/B112 - <reason>`. Re-raise or conversion to a domain error does not. A broad handler must not shadow a narrower one below it.
- Naive datetimes mixed with aware ones; unvalidated env-var parse; `dict.get(k, default)` where `None` is a valid value.
- Signature changed: grep every call site, including tests and patch targets.
- Check-then-act on files or state (TOCTOU); unclosed sqlite/file handles; `gh api` list calls without `--paginate`.
- A `--flag` that parses but is never read, or help text that disagrees with behavior.

## Patterns
- Optional deps (google-api, msal, yaml, docx) import lazily inside the function.
- New CLI goes through `CLIApp` and wires `--agentic`. Producers and structured output use the shared output writer; non-CLI modules use `logging`, not `print`. `print` of intended output in a CLI handler is fine.
- Commands that mutate external state default to preview and need explicit opt-in (`--apply`/`--force`) (`plan-apply-safety`).
- Output dirs use `core.paths.output_dir("<domain>")`, never a relative default (repo rule).
- Do not accept `X | dict` and lift internally; require the typed object (repo rule).
- Domain code returns dataclasses, not raw dicts (CLI and serialization code excepted); public functions have type hints.
- Internal moves update call sites; `bin/*` entry points stay stable (repo rule).

## Complexity
- Cognitive complexity max 15 (flag 11-15 early); nesting max 3.
- 5 real parameters; Click callbacks are exempt. qlty over-reports by one on keyword-only signatures (counts the bare `*`), so read the signature first.
- Files over ~800 lines need a split by responsibility; generated files, flat data tables and thin CLI wiring are exempt.

## Fix-round regressions
- A fix addresses the class, not the one instance: sweep sibling occurrences.
- A fix must not add a suppression to pass a gate, weaken an assertion, or leave the PR description stale.

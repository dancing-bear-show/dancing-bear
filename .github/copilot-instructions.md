# Copilot Code Review Instructions

Python 3.11 monorepo of personal-assistant CLIs under `src/` (`core` is the shared library). Primary consumers are LLM agents, so help text, `--agentic` schemas and capsules must be accurate and terse. Path-specific rules live in `.github/instructions/*.instructions.md`; detailed guides in `concerns/` win on disagreement, and `concerns/selection.yaml` is the source of truth for which guide applies to which path (Copilot cannot run the selector; read the YAML).

## Do NOT flag
- Imports used only in annotations under `TYPE_CHECKING` (with `from __future__ import annotations`).
- Diagnostics on stderr. Flag the reverse: data on stderr, or diagnostics on stdout.
- Style and import order (ruff formats), missing docstrings on internal functions.
- qlty artifacts: `function-parameters` over-reports by one on keyword-only signatures (counts the bare `*`); `similar-code` on `bin/*` symlinks, data tables and parallel test suites. Confirm a qlty finding is real before requesting a change.
- Anything CI already reports (lint, tests, types).

## Flag on sight: checks that pass while verifying nothing
- Bare `python3 -m unittest` in a worktree (resolves to another checkout). Require `make test` or `./bin/py`.
- Exit code 0 without a `Ran N tests` line.
- A `qlty check` or scan that covered zero files, or a surprisingly clean result.
- A guard or workflow that reports success without doing the work.
- Bare `ruff check` (no standalone ruff; use `make lint`).

## Priorities
1. Security: credentials in logs or output (mask before emit), shell injection, path traversal.
2. Breaking changes to public `bin/*` flags or subcommands. Internal APIs may change freely; no compat wrappers or re-export facades.
3. Silent failures, wrong exit codes, untested new paths (need happy and sad path).
4. Help text or capsules that disagree with the real CLI.
5. Cognitive complexity over 15, nesting over 3.

## Repo-wide conventions
- Optional deps import lazily. Mutating commands: plan, `--dry-run`, apply.
- Profiles in `~/.config/credentials.ini`; never secrets via flags.
- Generated output goes through `core.paths.output_dir("<domain>")`, never a relative path or the checkout.
- `# noqa:` takes ruff codes, `# nosec` bandit codes, `# NOSONAR` SonarQube codes; the rationale must be true.
- A fix addresses the class, not one instance; sweep siblings.
- Commits: `type(scope): description` (`feat fix docs refactor test chore ci`).

## Skip
`.venv/`, `__pycache__/`, `*.egg-info/`, `out/`, `_out/`, `backups/`, `_disasm/`, generated `.llm/` files.

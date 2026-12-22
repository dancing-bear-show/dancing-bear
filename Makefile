PYTHON ?= $(shell command -v python3.11 || command -v python3)
VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip

# Absolute path to THIS checkout's src/. Pinned explicitly because an inherited
# PYTHONPATH (from direnv in another checkout, or an activated venv belonging to
# the main repo) otherwise takes precedence over the editable install's .pth and
# silently resolves imports to that other tree. In a worktree that means tests
# pass against unmodified source — a false green. Always run tests via $(RUNPY).
SRC := $(CURDIR)/src
RUNPY := PYTHONPATH=$(SRC) $(PY)

.PHONY: venv venv-build dev-deps cov-deps dev-venv install test clean distclean agentic agentic-md cov cov-html bin-wrappers bin-wrappers-check deadcode typecheck typecheck-changed typecheck-ratchet typecheck-baseline

# Reuse a usable .venv (a dir, or a symlink to one as in agent worktrees):
# `python -m venv` on an existing symlink dies with "Unable to create directory".
# Usable = its python imports the optional deps venv-build installs. A missing
# or broken venv falls through to venv-build, which fails loudly if it cannot build.
VENV_CHECK := import yaml, textual, pptx, fitz
venv:
	@if $(PY) -c '$(VENV_CHECK)' >/dev/null 2>&1; then \
		echo "venv: reusing $(VENV)"; \
	else \
		$(MAKE) --no-print-directory venv-build; \
	fi

venv-build:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install -U pip
	# [tui] pulls textual. `make test` depends on this target, and the telemetry
	# TUI tests import textual directly — a plain `-e .` makes them fail on a
	# fresh clone, and makes coverage silently report those modules as 0%.
	# [slides] pulls python-pptx for the same reason: tests/slides_tests imports
	# it directly, so omitting it fails 603 tests on a fresh clone.
	# [pdf] pulls PyMuPDF, which src/core/pdf_forms.py and the fixture
	# generators under tests/receipts_fixtures/ need. Declaring it in [dev]
	# alone was not enough: this target installs the extras below, not [dev],
	# so a clean checkout still had no fitz.
	$(PY) -m pip install -e ".[tui,slides,pdf]"
	# Ensure wrappers are executable
	chmod +x bin/* 2>/dev/null || true

# Dev tools the lint/type gates run. Install only when missing, and never
# through a symlinked .venv: pip install -e would re-point the owning checkout's
# editable install at this one (and a pip run there mutates a shared venv).
# The importable parts of [dev]: its own tools plus the bs4 extra it pulls in, so
# mypy sees what CI sees. rumps ([menubar]) is darwin-only and left out.
DEV_CHECK := import vulture, mypy, pytest, bs4
dev-deps: venv
	@if $(PY) -c '$(DEV_CHECK)' >/dev/null 2>&1; then :; \
	elif [ -L $(VENV) ]; then \
		echo "ERROR: $(VENV) is a symlink and lacks dev tools (vulture, mypy, pytest, bs4); install them from the checkout that owns the venv (run 'make dev-venv' there)" >&2; \
		exit 1; \
	else \
		$(PIP) install -q -e ".[dev]"; \
	fi

# coverage for cov/cov-html; same symlink rule as dev-deps.
cov-deps: venv
	@if $(PY) -c 'import coverage' >/dev/null 2>&1; then :; \
	elif [ -L $(VENV) ]; then \
		echo "ERROR: $(VENV) is a symlink and lacks coverage; install it from the checkout that owns the venv" >&2; \
		exit 1; \
	else \
		$(PY) -m pip install coverage || true; \
	fi

dev-venv:
	$(PYTHON) -m venv $(VENV)
	$(PY) -m pip install -U pip setuptools wheel
	# Dev deps (pytest etc.)
	$(PY) -m pip install -r requirements-dev.txt || true
	# Install package editable with the dev extra. [dev] includes textual so the
	# telemetry TUI modules are importable locally and coverage matches CI —
	# a plain `-e .` leaves them unimportable and silently at 0%.
	$(PY) -m pip install -e ".[dev]"
	# Ensure wrappers are executable
	chmod +x bin/* || true

install: venv

# No -v: with ~11.9k tests it prints a line per test, burying the `Ran N tests`
# summary and the OK/FAILED verdict under tens of thousands of lines. Failures
# are reported identically either way -- name, file, line, and assertion message
# all still appear -- so -v costs scrollback without adding diagnostics.
#
# TESTS narrows the run with the same pinned PYTHONPATH, passed straight to
# `python -m unittest`:
#   make test TESTS=tests.mail_tests.test_config_resolver
#   make test TESTS="discover -s tests/mail_tests -t ."
# Prefer this to a hand-typed `PYTHONPATH=... python3 -m unittest`: worktree-
# isolated Claude Code sessions refuse any command prefixed with PYTHONPATH=.
TESTS ?=
test: venv check-tests
	$(RUNPY) -m unittest $(TESTS)

# Lint with the same ruff build CI uses (qlty's pinned tool cache) rather than
# whatever `ruff` happens to be on PATH — there usually isn't one, and a bare
# `ruff check` then fails as "command not found" or, worse, runs a drifted
# version. bin/ruff-resolve.sh handles the lookup and explains the fix if the
# cache is cold.
# RUFF_PATHS must cover every tracked .py that CI's `qlty check` lints. A
# directory missing here passes `make lint`/`fmt-check` locally and fails only
# at CI: first workflows/code/scripts/, then .claude/hooks/ and configs/, which
# sat unformatted with lint findings until added. Check for stragglers with
#   git ls-files '*.py' | grep -vE '^(src|tests|bin|workflows|\.claude/hooks|configs)/'
RUFF_PATHS := $(SRC) tests bin workflows .claude/hooks configs
.PHONY: lint
lint:
	@bin/ruff-resolve.sh check $(RUFF_PATHS)

.PHONY: lint-fix
lint-fix:
	@bin/ruff-resolve.sh check --fix $(RUFF_PATHS)

# Companion to `lint`: shellcheck over every tracked bash script, found by shebang.
# qlty skips extensionless scripts (most of bin/), so `lint` and `qlty check` miss them.
.PHONY: shellcheck
shellcheck:
	@bin/shellcheck-all.sh

# Formatter. CI enforces it through qlty's ruff "format" driver, so `fmt-check`
# failing locally means `qlty check` will fail in CI too. The pre-commit hook in
# .githooks/ runs both lint-fix and fmt on staged files (`make hooks`).
.PHONY: fmt
fmt:
	@bin/ruff-resolve.sh format $(RUFF_PATHS)

.PHONY: fmt-check
fmt-check:
	@bin/ruff-resolve.sh format --check $(RUFF_PATHS)

# A test directory without __init__.py is skipped silently by `unittest discover`,
# so its tests never run and the module it covers reports 0% as if untested. Same
# outcome when the __init__.py is gitignored: it passes locally and never reaches
# CI. Both have happened here — guard runs before the suite so the failure is loud.
.PHONY: check-tests
check-tests:
	@$(PYTHON) bin/check_test_discovery.py

# Fail loudly if imports resolve outside this checkout (see SRC comment above).
.PHONY: check-env
check-env: venv
	@$(RUNPY) -c "import pathlib, sys, core; \
	src = pathlib.Path('$(SRC)').resolve(); \
	got = pathlib.Path(core.__file__).resolve(); \
	sys.exit(0) if src in got.parents else (print(f'ERROR: core resolves to {got}, expected under {src}'), sys.exit(1))"
	@echo "OK: imports resolve to $(SRC)"
	@$(RUNPY) -c "import sys; \
[print(f'OK: PyYAML importable under {sys.executable}')] if [__import__('yaml')] else None" \
	2>/dev/null || (echo "ERROR: PyYAML not importable under $$($(RUNPY) -c 'import sys; print(sys.executable)') — run make venv" >&2; exit 1)

# The [tui] extra comes from the venv target above. An optional dep missing at
# collection time reports its modules as 0% rather than as skipped, which reads
# identically to untested code — so coverage must match CI's install.
cov: cov-deps check-tests
	$(RUNPY) -m coverage run -m unittest -q || true
	$(PY) -m coverage combine || true
	$(PY) -m coverage report -m

cov-html: cov-deps
	$(RUNPY) -m coverage run -m unittest -q || true
	$(PY) -m coverage combine || true
	$(PY) -m coverage html && echo "Open ./htmlcov/index.html"

clean:
	rm -rf $(VENV)

distclean: clean
	# Ephemeral outputs and caches
	rm -rf _out logs htmlcov .coverage .coverage.*
	# Python caches and test artifacts
	find . -type d -name __pycache__ -prune -exec rm -rf {} + || true
	find . -type d -name .pytest_cache -prune -exec rm -rf {} + || true
	# Local tooling caches (safe to purge)
	rm -rf .mypy_cache .cache .direnv || true
	# Packaging metadata
	rm -rf *.egg-info personal_assistants.egg-info || true
	@echo "Distclean complete."

agentic:
	@echo "== Mail Assistant Agentic =="
	@./bin/mail-assistant --agentic || ./bin/mail_assistant --agentic || true
	@echo
	@echo "== Calendar Assistant Agentic =="
	@./bin/calendar --agentic || ./bin/calendar-assistant --agentic || true
	@echo
	@echo "== Maker Agentic =="
	@./bin/llm-maker agentic --stdout || true

agentic-md:
	@mkdir -p .llm
	@echo "Writing Mail Assistant capsules to .llm/…"
	@./bin/llm agentic --write .llm/AGENTIC.md || true
	@./bin/llm domain-map --write .llm/DOMAIN_MAP.md || true
	@echo "Writing Calendar Assistant capsules to .llm/…"
	@./bin/llm-calendar agentic --write .llm/AGENTIC_CALENDAR.md || true
	@./bin/llm-calendar domain-map --write .llm/DOMAIN_MAP_CALENDAR.md || true
	@echo "Writing Maker capsules to .llm/…"
	@./bin/llm-maker agentic --write .llm/AGENTIC_MAKER.md || true
	@./bin/llm-maker domain-map --write .llm/DOMAIN_MAP_MAKER.md || true
	@echo "Done. Files:"
	@ls -1 .llm/AGENTIC*.md .llm/DOMAIN_MAP*.md 2>/dev/null || true

bin-wrappers:
	@echo "Regenerating bin/ wrappers from _wrappers.yaml..."
	@$(PYTHON) bin/_gen_wrappers.py
	@echo "Done."

bin-wrappers-check:
	@$(PYTHON) bin/_gen_wrappers.py --check

# Wire .githooks/ as the active git hooks directory for this checkout.
# Run once after cloning. bin/bootstrap reminds you to do this.
.PHONY: hooks
hooks:
	git config core.hooksPath .githooks
	@echo "Git hooks directory set to .githooks/ (pre-commit, commit-msg and pre-push active)"

# The .claude/hooks guard suites, for running them directly.
#
# `make test` and CI already cover these through tests/infra/test_guard_hooks_suites.py,
# which shells out to the same scripts and is picked up by unittest discovery. This
# target exists for iterating on a hook without paying for the whole Python suite --
# it is a convenience, not the enforcement point. Adding a new *.test.sh needs no
# change here or in CI; the wrapper discovers the directory and fails if a suite on
# disk is not wired in.
.PHONY: hooks-test
hooks-test:
	@for s in .claude/hooks/tests/*.test.sh; do \
		echo "== $$s"; bash "$$s" || exit 1; \
	done

deadcode: dev-deps
	@$(PY) -m vulture --config pyproject.toml

# Report-only, like deadcode: prints findings and always exits 0. CI does not
# run mypy, so a non-zero exit here would fail local runs on a standard nobody
# enforces. Scope it with TYPECHECK_PATHS to focus on one package:
#   make typecheck TYPECHECK_PATHS=src/core
# (Deliberately not SRC — that is the absolute path pinned onto PYTHONPATH for
# test resolution, and overriding it would repoint imports at a partial tree.)
TYPECHECK_PATHS ?= src
.PHONY: typecheck
typecheck: dev-deps
	@$(PY) -m mypy $(TYPECHECK_PATHS) --ignore-missing-imports || true

# The two gates that DO fail, alongside the report-only target above.
#
# typecheck-changed gates new work: mypy over only the files this branch
# changed, blocking on any error in a file that was clean at baseline. Files
# already carrying errors are grandfathered via typecheck-baseline.json, so
# nobody is blocked by debt they did not write.
#
# typecheck-ratchet gates the whole repo: it fails only if a package's error
# count grew. Together they mean the number can go down but never up.
#
# TYPECHECK_BASE selects what "changed" is measured against. Three dots, always:
#   make typecheck-changed TYPECHECK_BASE=origin/main
TYPECHECK_BASE ?= main
.PHONY: typecheck-changed typecheck-ratchet typecheck-baseline
typecheck-changed: dev-deps
	@$(PY) bin/mypy_ratchet.py changed --base $(TYPECHECK_BASE)

typecheck-ratchet: dev-deps
	@$(PY) bin/mypy_ratchet.py ratchet

# Regenerates typecheck-baseline.json. Run this after fixing type errors, then
# commit the file. Deliberately manual: auto-updating would let a regression
# rewrite its own ceiling.
typecheck-baseline: dev-deps
	@$(PY) bin/mypy_ratchet.py update-baseline

---
applyTo: "tests/**/*.py,**/test_*.py"
---
# Test review concerns

Source of truth: `concerns/tests.md` (+ `correctness.md`). The guide wins on disagreement. Bullets marked (repo rule) come from CLAUDE.md, not a guide.

- Happy and sad path. A sad-path test must be distinguishable from a skip and must fail without the guard it covers (`test-passes-without-the-guard`, `sad-path-indistinguishable-from-skip`).
- A test asserts behavior. No import-only tests written to lift coverage; a 0% module needs a reason before it is exempted (repo rule).
- Use specific assertions: `assertEqual`/`assertIn`/`assertIsInstance`/`assertGreater`, not `assertTrue(x is not None)`, `assertTrue(a > b)` or bare `assert x` (`weak-assertion`).
- An `if`-guarded assertion needs a counterpart assertion for the other branch (`conditional-test-assertion`). A mock set up without an assertion that it was used is a finding (`mock-setup-no-assertion`).
- `patch` the name where it is looked up, not where it is defined (`patch-target-wrong`). Do not patch an inert symbol.
- Mocks bind to the real interface (autospec or shared fakes). Use `tests/fakes/` and `tests/fixtures.py`; do not re-implement them.
- Patch all HTTP and socket calls (`network-not-mocked`). Do not add a bare skip to a new test (`gate-suppressions-added`).
- Subprocess tests assert argv element by element, with no `shell=`, and assert the process is not invoked when a pre-check fails (repo rule).
- No hardcoded `/tmp`. No fixed timestamps in time-window or `--since` fixtures. No `Path(__file__).parents[N]` guessing and no cwd-as-repo-root assumptions. Avoid date-rollover flakiness. Env isolation restores the incoming value.
- Fixtures are never seeded from real profile data; goldens are committed permanently (repo rule).
- Run with `make test`, `./bin/py -m unittest`, or `PYTHONPATH="$PWD/src"` pinned. Bare `python3 -m unittest` in a worktree can resolve to another checkout and pass vacuously (repo rule).
- Exit code 0 is not proof the suite ran: require the `Ran N tests` line (repo rule).

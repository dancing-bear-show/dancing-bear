**Claude finished @brian-sherwin's task in 3m 35s** —— [View job](https://github.com/dancing-bear-show/dancing-bear/actions/runs/50144976782)

---
### Review: PR #531, `cli-expansion-build` and fragment repairs

- [x] Gather context (diff, CLAUDE.md)
- [x] Review shared scripts (`changed_set.py`, `coverage_classify.py`, `suite_verdict.py`)
- [x] Review fragment repairs (expand-coverage, simplify, batch-fix-verify, consolidate-schema, code-review-swarm)
- [x] Review `cli-expansion-build.yaml` (prepare-branch, commit stages, verify; I skimmed the rest)
- [x] Run the new tests: `make test TESTS="tests.workflow_tests.test_workflow_shared_scripts tests.workflow_tests.test_shipped_catalog"` gave `Ran 59 tests`, OK
- [x] Post findings

No blockers. Moving the parser, verdict and classifier into typed, tested scripts is the right call, and the three helpers hold up. I checked:

- **Renames:** with `-z`, git writes the new path first and the old path second; the parser expects that order.
- **Pure deletions:** a `-U0` hunk like `+N,0` adds no changed lines.
- **`.coveragerc` omits:** `configparser` drops the comment lines inside `omit`, leaving `['.venv/*', 'tests/*', '*/test_*.py', 'setup.py', '*/__main__.py']`.
- **Status line:** `make test` prints `OK: all 100 test directories are discoverable`, and `_STATUS_RE` correctly skips it.
- **`param_rules`:** values are checked with `re.fullmatch`, so the unanchored `[1-9][0-9]?|100` is safe.

There is one real logic gap and a few smaller points.

---

### 🟡 Suggestions

**1. A test that passes on retry can never get through `cov-coverage-gate`.** See `workflows/shared/expand-coverage.yaml:448` vs `:454`.

`verify-coverage` retries new failures once and records any that pass as `flaky_tests` (`:371`). Check 4 (`tests_ok`) accepts those. But check 3 (`exit_codes`) only allows a non-zero test exit when the verdict reason is `"baseline-only failures"`. After a flake, `verify-cov-exit.txt` is still non-zero and the verdict is red, so check 3 is false and the gate fails. This contradicts the header's own policy ("a pass on retry is reported as flaky … instead of failing the run").

**Fix:** in check 3, also accept a non-zero test exit when every id in the verdict's `"new"` list is in `coverage-verified.json` `"flaky_tests"`, the same condition check 4 uses.
[Fix this →](https://claude.ai/code?q=In%20workflows%2Fshared%2Fexpand-coverage.yaml%20cov-coverage-gate%20check%203%20%28exit_codes%2C%20~line%20448%29%2C%20also%20accept%20a%20non-zero%20test_path_exit_code%2Fcoverage_run_exit_code%20when%20every%20id%20in%20the%20suite%20verdict%27s%20%22new%22%20list%20is%20recorded%20in%20coverage-verified.json%20flaky_tests%2C%20matching%20check%204.%20Add%20a%20text-level%20test%20in%20tests%2Fworkflow_tests%2Ftest_workflow_shared_scripts.py.%20Branch%3A%20feat%2Fcli-expansion-workflow&repo=dancing-bear-show/dancing-bear)

**2. Flaky tests are handled differently across stages, despite the header saying one rule judges every run.**
- `green-suite` (`cli-expansion-build.yaml:1553`) and `verify-coverage` retry once.
- `verify` (`:2135`, `max_revisions: 0`) has no retry. A test that `green-suite` already marked flaky becomes a CRITICAL finding if it flakes again, and the whole run fails.
- `batch-fix-verify` (`batch-fix-verify.yaml:94`) also has no retry. It goes straight to a "targeted fix", so a flake prompts the agent to edit source or tests to "fix" a non-bug.

**Fix:** put the same one-shot id retry in both stages before anything counts as red or any fix is attempted.

**3. `suite_verdict.judge` compares the exit code with the exact string `"0"`** (`suite_verdict.py:68`). The prompts say to pass "the contents of" the exit-code file. If an agent reads it with the Read tool and passes `"0\n"`, or adds stray whitespace, a green run is judged red. That fails safe, but it would send a clean run into fix cycles. A one-line fix: `exit_code.strip() == "0"`, plus a test case.

### 🟢 Nice to have

**4. `checkpoint-commit` runs `ruff check --fix` + `format` after `cov-coverage-gate`** (`cli-expansion-build.yaml`, checkpoint-commit Step 5). The resulting edits are committed before any test re-runs them; `verify` catches a problem later, but only after the fix-review loop. Since `green-suite` already autofixes, this pass should normally change nothing. Consider failing if `autofixed_files` is non-empty rather than committing it silently, or at least showing it at the human gate.

**5. `changed_set.filter_paths` uses `os.path.relpath(workspace)`, which is relative to the current directory** (`changed_set.py:41`). `git status` paths are always relative to the repo root, so the workspace filter only works when the script runs from the root. That's true for every caller today; a `--root` argument or `git rev-parse --show-toplevel` would make the assumption explicit.

**6. The prompt text is large and repeated.** The SUITE VERDICT paragraph appears 5× in `cli-expansion-build.yaml` and 3× in `expand-coverage.yaml`, and CLAIMED SET appears 3×. The drift tests (`test_claimed_set_text_is_identical_in_three_stages`, `VERDICT_TEXT_RE`) keep the copies identical, which is good. Longer term, an engine-level shared-text include would shrink this 2.2k-line file a lot.

**7. In `cli-expansion-build`, `source_root`/`test_path` only matter as the fallback scope.** `write-changed-files` always produces `context/changed-files.json`, so coverage uses the changed-files scope. That's fine, but the invocation table in the header suggests they control coverage scope. One line in the header would clear it up, e.g. for `google-publish` with `source_root=src/`.

### Checked and fine
- **`prepare-branch`:** refuses main, a detached HEAD and stacked branches; requires `baseline_head == merge_base`; renames the branch only after every check passes.
- **Commit stages:** stage by name, check the staged set against the claimed set, use `git commit -F` with the message in a file, and never use `--amend` or `--no-verify`.
- **Resume check:** recovers a commit only when the subject, the `Workflow-Run:` id and the claimed paths all match, which is safe.
- **consolidate-schema:**
  - Its new `write-changed-files` stage diffs committed changes against the merge-base, after `merge-worktrees`.
  - It falls back to whole-file coverage when there is no `branch.json`.
  - `cr-validate-code` now runs after `cov-coverage-gate`.
- **`simplify` / `batch-fix-verify`:** the added Write tool and `files_touched` manifests fill the gaps the PR describes.
- **Catalog baseline:** going from 12 to 15 is justified by the three known fan-out warnings that come in with the swarm include under the `review` prefix.

I haven't done a live `/workflow` run, which matches the unchecked item in the test plan. Finding #1 would only show up there, the first time a test flakes during the coverage run.

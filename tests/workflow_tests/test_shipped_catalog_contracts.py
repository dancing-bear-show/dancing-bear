"""Validate-stage contract fit, isolated-stage commit instructions and the commit-instruction predicate.

Contract tests for the SHIPPED workflow catalog under ``workflows/``.

Every other test in this package builds synthetic YAML in a tmp_path fixture,
which exercises the engine but never the 57 workflow definitions the repo
actually ships. A definition could therefore be committed with a broken DAG,
a dangling ``depends_on``, or a stage whose contract is silently discarded at
dispatch, and nothing in ``make test`` or CI would notice — ``./bin/workflow
lint`` is a thing an author has to remember to run by hand.

These tests close that gap. They read the real files and assert properties
that must hold for every shipped workflow, so a broken definition fails the
suite rather than failing at run time in front of a user.

Scope note: this is a *static* contract check, not an execution test. It
proves each definition parses, compiles and declares its stages coherently —
not that the agents it spawns do the right thing.
"""

from __future__ import annotations

import unittest

from tests.workflow_tests.shipped_catalog_helpers import (
    _CONTRACT_DESCRIPTION_CHARS,
    _baseline,
    _commits,
    _has_short_description,
    _has_unnegated_commit_instruction,
    _has_validation_block,
    _iter_isolated_stages,
    _iter_validate_stages,
    _stage_key,
)


class TestValidateKindContractFits(unittest.TestCase):
    """A kind:validate stage's contract must fit the validate prompt shape.

    workflow/dispatch.py's _validate() renders the description under
    ``## Task``, then the validation block, then a generic findings-array
    block and claim-extraction instructions. A long, prescriptive contract
    competes with that appended block (see ``validate-kind-custom-output-contract``
    in concerns/workflow-fanout.md), and a stage with no validation block
    renders no criteria at all. The stage still runs and produces plausible
    findings, so the mismatch looks like a working stage.
    """

    def test_validate_stages_declare_a_validation_block(self) -> None:
        """A validate stage with no validation.criteria renders no criteria.

        Its prompt has no Criteria section, and with no validation block at
        all it also reads ``## Strategy: unknown``.
        """
        grandfathered = _baseline()["validate_stage_missing_validation_block"]
        offenders: list[str] = []
        for path, stage in _iter_validate_stages():
            key = _stage_key(path, stage.get("name"))
            if not _has_validation_block(stage) and key not in grandfathered:
                offenders.append(key)
        self.assertEqual(
            offenders,
            [],
            "kind:validate stages declare no validation.criteria. Their "
            "prompts (workflow/dispatch.py's _validate) render no Criteria "
            "section, so the only contract is the description. Add validation.criteria, or use kind:execute:\n  "
            + "\n  ".join(offenders),
        )

    def test_long_contracts_do_not_live_on_validate_stages(self) -> None:
        """A multi-step protocol in description must use kind:execute.

        A long prescriptive contract on a validate stage competes with the
        appended findings-array block and the generic claim-extraction
        instructions. This check caught qwen-local-handler's
        adversarial-test-review and integrate stages, whose descriptions
        carried an eight-item review protocol and a full gate sequence.
        Long multi-step protocols belong on kind:execute.
        """
        grandfathered = _baseline()["validate_stage_long_description"]
        offenders: list[str] = []
        for path, stage in _iter_validate_stages():
            key = _stage_key(path, stage.get("name"))
            if not _has_short_description(stage) and key not in grandfathered:
                size = len(str(stage.get("description") or ""))
                offenders.append(f"{key} ({size} chars)")
        self.assertEqual(
            offenders,
            [],
            "kind:validate stages carry a description longer than "
            f"{_CONTRACT_DESCRIPTION_CHARS} chars, which competes with the "
            "findings-array block appended to every validate prompt. "
            "Switch these to kind:execute and keep the contract in "
            "description, or move the contract into validation.criteria:\n  "
            + "\n  ".join(offenders),
        )


class TestIsolatedStagesCommit(unittest.TestCase):
    """An isolation:worktree stage that writes code must commit it.

    .claude/skills/workflow/SKILL.md's isolation protocol is explicit: git
    merge moves commits, not uncommitted files. An isolated agent that edits
    its worktree and returns without committing leaves nothing to merge —
    the merge succeeds against an empty branch and the stage reports success
    while no code lands.
    """

    def test_isolated_stages_mention_committing(self) -> None:
        """Every isolated stage's description must tell the agent to commit."""
        grandfathered = _baseline()["isolated_stage_without_commit"]
        offenders = [
            _stage_key(path, stage.get("name"))
            for path, stage in _iter_isolated_stages()
            if not _commits(stage) and _stage_key(path, stage.get("name")) not in grandfathered
        ]
        self.assertEqual(
            offenders,
            [],
            "stages declare isolation:worktree but never instruct the agent "
            "to commit, so their edits cannot be merged back and will be "
            "silently lost (see .claude/skills/workflow/SKILL.md, isolation "
            "protocol step c):\n  " + "\n  ".join(offenders),
        )


class TestCommitInstructionPredicate(unittest.TestCase):
    """``_has_unnegated_commit_instruction`` must read the lead-in, not the token.

    Every negated case is paired with its affirmative twin so a test cannot
    pass merely because the predicate rejects everything (or accepts it).
    """

    def _assert_verdicts(self, cases: dict[str, bool]) -> None:
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIs(_has_unnegated_commit_instruction(text), expected)

    def test_original_negators_invert_the_instruction(self) -> None:
        self._assert_verdicts(
            {
                "Do not commit before you finish.": False,
                "Never run git commit here.": False,
                "You must not, under any circumstances, commit before you finish.": False,
                "Commit before you finish.": True,
            }
        )

    def test_avoidance_and_omission_negators_invert_the_instruction(self) -> None:
        self._assert_verdicts(
            {
                "Avoid git commit in this stage.": False,
                "Avoid `git commit` in this stage.": False,
                "Avoiding git commit keeps the tree clean.": False,
                "Skip git commit.": False,
                "Skipping the git commit is fine.": False,
                "Refrain from git commit.": False,
                "Omit the git commit.": False,
                "Forgo the git commit.": False,
                "Stash rather than git commit.": False,
                "Use stash instead of git commit.": False,
                "There is no need to git commit.": False,
                "You are not allowed to git commit.": False,
                "You are forbidden to git commit.": False,
                "Neither stash nor git commit.": False,
                "Run git commit in this stage.": True,
            }
        )

    def test_modal_negators_invert_the_instruction(self) -> None:
        self._assert_verdicts(
            {
                "You shouldn't commit before you finish.": False,
                "You should not commit before you finish.": False,
                "You mustn't commit before you finish.": False,
                "You mustn’t commit before you finish.": False,
                "The agent won't git commit.": False,
                "You need not commit before you finish.": False,
                "You should commit before you finish.": True,
            }
        )

    def test_bare_no_and_not_negate_only_when_adjacent(self) -> None:
        self._assert_verdicts(
            {
                "Make no git commit.": False,
                "Make no `git commit`.": False,
                "Do NOT git commit.": False,
                # Given any filler, "no" would swallow an ordinary condition.
                "If there are no failures, commit before you finish.": True,
                "The note field is optional; commit before you finish.": True,
            }
        )

    def test_negator_does_not_reach_across_a_clause_break(self) -> None:
        # consolidate-schema.yaml::test-e2e-data: the "never" governs the
        # staging shortcut, and the dash plus "and" start a new clause.
        self._assert_verdicts(
            {
                "Stage them by name — never `git add -A` — and commit them "
                "before you finish.": True,
                "Never `git add -A`, then git commit.": True,
                "Skip the lint step and commit before you finish.": True,
                "Never stage with -A. Commit before you finish.": True,
                "Do not stage with -A; commit before you finish.": True,
            }
        )

    def test_one_standing_instruction_survives_a_negated_carve_out(self) -> None:
        # qwen-local-handler.yaml::impl-heartbeat: commit, but skip it on the
        # no-change route. The carve-out is itself negated and must not poison
        # the affirmative instruction.
        heartbeat = (
            "COMMIT BEFORE FINISHING, IF YOU CHANGED ANY FILE.\n"
            "  git add src/worker/queue_ops.py\n"
            '  git commit -m "fix(worker): keep a live heartbeat"\n'
            "Route (a) is NO code change by design, so there is nothing to "
            "stage and `git commit` would fail with an empty index. On route "
            "(a), skip the commit entirely, record commit_sha: null and finish."
        )
        carve_out_only = (
            "On route (a), skip the commit entirely, record commit_sha: null and finish."
        )
        self._assert_verdicts({heartbeat: True, carve_out_only: False})

    def test_commit_sha_and_plural_commits_are_not_instructions(self) -> None:
        self._assert_verdicts(
            {
                'Record "commit_sha": "<sha>" before you finish.': False,
                "git merge moves COMMITS, not files, so finish cleanly.": False,
            }
        )

"""Tests for workflow.review_rounds fetch helpers and the review-rounds CLI.

Tests for workflow.review_rounds and the ./bin/workflow review-rounds subcommand.

Covers:
- Round assignment from Copilot review commit OIDs (other bots never open a round)
- line and original_line kept separate
- Stale summary.json / pr<N>.json removed before a run
- CLI: --prs parsing/dedupe, --recent bounds and count check, --min-threads defaults
- Null round for threads whose commit is not in any bot review
- Bot vs human classification by __typename (not login)
- Thread pagination (truncated -> exit 1)
- Reviews pagination and count-check (truncated -> exit 1)
- Comment count-check per thread (truncated -> exit 1)
- Commit pagination via REST
- --min-threads filter in summary.json
- Body truncation at 1500 chars
- unplaced_threads count in summary (not in round0 or later)
- review_bodies count in summary (bot reviews with non-empty body)
- Sad paths: API failure, truncated pagination
"""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.fixtures import TempDirMixin
from tests.workflow_tests.helpers.review_rounds import (
    FakeGhTransport,
    _bot_review,
    _commit_page,
    _new_gh,
    _reviews_response,
    _setup_pr,
    _thread_node,
)
from workflow.review_rounds import _fetch_commit_headlines, fetch_recent_prs


class TestFetchCommitHeadlines(unittest.TestCase):
    def test_gh_error_propagates(self) -> None:
        from core.gh_cli import GhError

        fake = FakeGhTransport()
        fake.push_api_error("HTTP 404")
        with self.assertRaises(GhError) as ctx:
            _fetch_commit_headlines(_new_gh(fake), "o", "r", 1, expected=1)
        self.assertIn("HTTP 404", str(ctx.exception))

    def test_unknown_expected_count_is_truncated(self) -> None:
        fake = FakeGhTransport()
        fake.push_api([_commit_page([("a" * 40, "x")])])
        headlines, truncated = _fetch_commit_headlines(_new_gh(fake), "o", "r", 1, expected=None)
        self.assertEqual(headlines, {"a" * 40: "x"})
        self.assertTrue(truncated)

    def test_matching_count_is_complete(self) -> None:
        fake = FakeGhTransport()
        fake.push_api([_commit_page([("a" * 40, "x\nbody")]), _commit_page([("b" * 40, "y")])])
        headlines, truncated = _fetch_commit_headlines(_new_gh(fake), "o", "r", 1, expected=2)
        self.assertEqual(headlines, {"a" * 40: "x", "b" * 40: "y"})
        self.assertFalse(truncated)


class TestFetchPrReviews(unittest.TestCase):
    def test_pages_past_100_reviews(self) -> None:
        from core.github.threads import fetch_pr_reviews

        page1 = [_bot_review(f"{i:040d}") for i in range(100)]
        page2 = [_bot_review(f"{i:040d}") for i in range(100, 105)]
        fake = FakeGhTransport()
        fake.push_graphql(
            _reviews_response(page1, total=105, has_next=True, cursor="c1", commit_count=7)
        )
        fake.push_graphql(_reviews_response(page2, total=105, has_next=False, commit_count=7))
        got = fetch_pr_reviews(_new_gh(fake), "o", "r", 1)
        self.assertEqual(len(got.nodes), 105)
        self.assertFalse(got.truncated)
        self.assertEqual(got.commit_count, 7)
        graphql_calls = [c for c in fake.calls if c[:3] == ["gh", "api", "graphql"]]
        self.assertEqual(len(graphql_calls), 2)

    def test_short_second_page_is_truncated(self) -> None:
        from core.github.threads import fetch_pr_reviews

        fake = FakeGhTransport()
        fake.push_graphql(
            _reviews_response([_bot_review("a" * 40)] * 100, total=150, has_next=True, cursor="c1")
        )
        fake.push_graphql(
            _reviews_response([_bot_review("b" * 40)] * 10, total=150, has_next=False)
        )
        got = fetch_pr_reviews(_new_gh(fake), "o", "r", 1)
        self.assertEqual(len(got.nodes), 110)
        self.assertTrue(got.truncated)


def _pr_total(total: int) -> dict[str, Any]:
    return {"repository": {"pullRequests": {"totalCount": total}}}


class TestFetchRecentPrs(unittest.TestCase):
    def test_returns_most_recent_any_state_descending(self) -> None:
        fake = FakeGhTransport()
        fake.push_graphql(_pr_total(400))
        fake.push_pr_list([431, 433, 432, 430, 429])
        got = fetch_recent_prs(_new_gh(fake), "o", "r", 5)
        self.assertEqual(got, [433, 432, 431, 430, 429])
        (call,) = [c for c in fake.calls if c[:3] == ["gh", "pr", "list"]]
        self.assertEqual(call[call.index("--state") + 1], "all")
        self.assertEqual(call[call.index("--limit") + 1], "5")

    def test_short_listing_fails(self) -> None:
        from core.gh_cli import GhError

        fake = FakeGhTransport()
        fake.push_graphql(_pr_total(400))
        fake.push_pr_list([3, 2, 1])
        with self.assertRaises(GhError) as ctx:
            fetch_recent_prs(_new_gh(fake), "o", "r", 5)
        self.assertIn(
            "listing returned 3 PRs, expected 5 (400 in the repository)", str(ctx.exception)
        )

    def test_small_repo_returns_all_it_has(self) -> None:
        fake = FakeGhTransport()
        fake.push_graphql(_pr_total(3))
        fake.push_pr_list([1, 2, 3])
        self.assertEqual(fetch_recent_prs(_new_gh(fake), "o", "r", 5), [3, 2, 1])

    def test_count_bounds(self) -> None:
        for bad in (0, 201):
            with self.subTest(count=bad), self.assertRaises(ValueError) as ctx:
                fetch_recent_prs(_new_gh(FakeGhTransport()), "o", "r", bad)
            self.assertIn("1..200", str(ctx.exception))


# ---------------------------------------------------------------------------
# CLI: ./bin/workflow review-rounds
# ---------------------------------------------------------------------------


class TestReviewRoundsCLI(TempDirMixin, unittest.TestCase):
    def _main(self, argv: list[str], fake: FakeGhTransport | None = None) -> tuple[int, str, str]:
        from workflow.cli import main

        gh = _new_gh(fake or FakeGhTransport())
        out, err = io.StringIO(), io.StringIO()
        with (
            patch("core.github.client", return_value=gh),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            rc = main(["review-rounds", *argv, "--out-dir", str(Path(self.tmpdir) / "o")])
        return rc, out.getvalue(), err.getvalue()

    def _five_thread_pr(self, fake: FakeGhTransport, pr_oid: str = "d" * 40) -> None:
        _setup_pr(
            fake,
            reviews=[_bot_review(pr_oid)],
            threads=[_thread_node(f"T{i}", oid=pr_oid) for i in range(5)],
            commits=[(pr_oid, "fix")],
        )

    def test_invalid_prs_rejected(self) -> None:
        rc, _, err = self._main(["--prs", "12,abc"])
        self.assertEqual(rc, 1)
        self.assertIn("invalid --prs value 'abc'", err)

    def test_zero_pr_rejected(self) -> None:
        rc, _, err = self._main(["--prs", "0"])
        self.assertEqual(rc, 1)
        self.assertIn("invalid --prs value '0'", err)

    def test_prs_comma_only_rejected(self) -> None:
        rc, _, err = self._main(["--prs", ","])
        self.assertEqual(rc, 1)
        self.assertIn("--prs names no PR numbers", err)

    def test_recent_bounds_rejected(self) -> None:
        for bad in ("0", "201", "-3"):
            with self.subTest(recent=bad):
                rc, _, err = self._main(["--recent", bad])
                self.assertEqual(rc, 1)
                self.assertIn(f"--recent must be 1..200, got {bad}", err)

    def test_needs_exactly_one_selector(self) -> None:
        for argv in ([], ["--prs", "1", "--recent", "5"]):
            with self.subTest(argv=argv):
                rc, _, err = self._main(argv)
                self.assertEqual(rc, 1)
                self.assertIn("give exactly one of --prs or --recent", err)

    def test_negative_min_threads_rejected(self) -> None:
        rc, _, err = self._main(["--prs", "1", "--min-threads", "-1"])
        self.assertEqual(rc, 1)
        self.assertIn("--min-threads must be >= 0, got -1", err)

    def test_named_pr_under_default_floor_is_kept(self) -> None:
        """An explicit --prs list is never thread-filtered by the default floor."""
        fake = FakeGhTransport()
        self._five_thread_pr(fake)
        rc, _, _ = self._main(["--prs", "429"], fake)
        self.assertEqual(rc, 0)
        summary = json.loads((Path(self.tmpdir) / "o/summary.json").read_text())
        self.assertEqual([(r["pr"], r["threads"]) for r in summary], [(429, 5)])

    def test_explicit_min_threads_still_filters_prs(self) -> None:
        fake = FakeGhTransport()
        self._five_thread_pr(fake)
        rc, _, _ = self._main(["--prs", "429", "--min-threads", "15"], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads((Path(self.tmpdir) / "o/summary.json").read_text()), [])

    def test_prs_deduped_in_order(self) -> None:
        with patch("workflow.review_rounds.run_review_rounds", return_value=0) as run:
            rc, _, _ = self._main(["--prs", "9, 7,9,,8,7"])
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.kwargs["pr_numbers"], [9, 7, 8])
        self.assertEqual(run.call_args.kwargs["min_threads"], 0)

    def test_recent_branch_lists_then_applies_default_floor(self) -> None:
        fake = FakeGhTransport()
        fake.push_graphql(_pr_total(300))
        fake.push_pr_list([10, 12, 11])
        with patch("workflow.review_rounds.run_review_rounds", return_value=0) as run:
            rc, _, _ = self._main(["--recent", "3"], fake)
        self.assertEqual(rc, 0)
        self.assertEqual(run.call_args.kwargs["pr_numbers"], [12, 11, 10])
        self.assertEqual(run.call_args.kwargs["min_threads"], 15)

    def test_recent_short_listing_exits_1(self) -> None:
        fake = FakeGhTransport()
        fake.push_graphql(_pr_total(300))
        fake.push_pr_list([10])
        with patch("workflow.review_rounds.run_review_rounds", return_value=0) as run:
            rc, _, err = self._main(["--recent", "3"], fake)
        self.assertEqual(rc, 1)
        self.assertIn("listing returned 1 PRs, expected 3", err)
        run.assert_not_called()


# ---------------------------------------------------------------------------
# CLI registration tests
# ---------------------------------------------------------------------------


class TestCLIRegistration(unittest.TestCase):
    def test_review_rounds_in_agentic_capsule(self) -> None:
        """review-rounds appears in the agentic capsule."""
        from workflow.agentic import build_agentic_capsule

        capsule = build_agentic_capsule()
        self.assertIn("review-rounds", capsule)

    def test_review_rounds_command_parseable(self) -> None:
        """workflow CLI registers and parses review-rounds arguments."""
        from workflow.cli import main

        # --help raises SystemExit(0) from argparse; that proves the command is registered.
        out = io.StringIO()
        with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stdout(out):
            main(["review-rounds", "--help"])
        self.assertEqual(ctx.exception.code, 0)
        self.assertIn("--recent N", out.getvalue())

    def test_workflow_cli_agentic_includes_review_rounds(self) -> None:
        """The agentic schema emitted by the CLI includes review-rounds."""
        import io
        import sys

        from workflow.cli import main

        captured = io.StringIO()
        old = sys.stdout
        sys.stdout = captured
        try:
            main(["--agentic"])
        finally:
            sys.stdout = old
        self.assertIn("review-rounds", captured.getvalue())

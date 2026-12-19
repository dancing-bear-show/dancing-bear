"""Tests for workflow.review_rounds run_review_rounds and housekeeping.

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

from tests.fixtures import TempDirMixin
from tests.workflow_tests.helpers.review_rounds import (
    FakeGhTransport,
    _bot_review,
    _commit_page,
    _new_gh,
    _other_bot_review,
    _proc,
    _reviews_response,
    _setup_pr,
    _thread_node,
    _threads_response,
)
from workflow.review_rounds import run_review_rounds


def _run_captured(**kwargs: Any) -> tuple[int, str, str]:
    """Call run_review_rounds with stdout/stderr captured; return (rc, out, err)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = run_review_rounds(**kwargs)
    return rc, out.getvalue(), err.getvalue()


def _quiet_run(**kwargs: Any) -> int:
    return _run_captured(**kwargs)[0]


# ---------------------------------------------------------------------------
# Integration tests: run_review_rounds
# ---------------------------------------------------------------------------


class TestRunReviewRounds(TempDirMixin, unittest.TestCase):
    def _make_successful_fake(self, pr: int, oid: str, headline: str = "fix") -> FakeGhTransport:
        """Build a fake that returns one bot round and one thread."""
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        _setup_pr(
            fake,
            reviews=[_bot_review(oid)],
            threads=[_thread_node("T1", oid=oid)],
            commits=[(oid, headline)],
            title=f"PR #{pr}",
        )
        return fake

    def test_writes_pr_json(self) -> None:
        """run_review_rounds writes pr<N>.json to out_dir."""
        out = Path(self.tmpdir) / "out"
        oid = "1234abcd" * 5
        fake = self._make_successful_fake(42, oid)
        gh = _new_gh(fake)

        rc = _quiet_run(
            pr_numbers=[42],
            out_dir=out,
            min_threads=0,
            gh=gh,
        )
        self.assertEqual(rc, 0)
        pr_file = out / "pr42.json"
        self.assertTrue(pr_file.exists())
        data = json.loads(pr_file.read_text())
        self.assertEqual(data["pr"], 42)
        self.assertIn("rounds", data)
        self.assertIn("threads", data)
        self.assertEqual(data["rounds"][0]["round"], 0)
        self.assertEqual(data["rounds"][0]["commit"], oid)

    def test_writes_summary_json(self) -> None:
        """summary.json has one entry with correct stats."""
        out = Path(self.tmpdir) / "out"
        oid = "2345bcde" * 5
        fake = self._make_successful_fake(10, oid)
        gh = _new_gh(fake)

        rc = _quiet_run(
            pr_numbers=[10],
            out_dir=out,
            min_threads=0,
            gh=gh,
        )
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(len(summary), 1)
        row = summary[0]
        self.assertEqual(row["pr"], 10)
        self.assertEqual(row["bot_rounds"], 1)
        self.assertEqual(row["threads"], 1)
        self.assertIn("unplaced_threads", row)
        self.assertIn("review_bodies", row)

    def test_min_threads_filter(self) -> None:
        """PRs below --min-threads threshold are excluded from summary.json."""
        out = Path(self.tmpdir) / "out"
        oid = "3456cdef" * 5
        fake = self._make_successful_fake(77, oid)
        gh = _new_gh(fake)

        rc = _quiet_run(
            pr_numbers=[77],
            out_dir=out,
            min_threads=5,  # PR only has 1 thread -> filtered out
            gh=gh,
        )
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary, [])

    def test_exit_1_on_api_failure(self) -> None:
        """Returns exit code 1 when any PR's fetch fails."""
        out = Path(self.tmpdir) / "out"
        fake = FakeGhTransport()
        fake.push_graphql_error("not found")
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        gh = _new_gh(fake)

        rc = _quiet_run(
            pr_numbers=[99],
            out_dir=out,
            min_threads=0,
            gh=gh,
        )
        self.assertEqual(rc, 1)

    def test_exit_1_on_truncated_reviews(self) -> None:
        """Returns exit code 1 when reviews pagination is truncated."""
        out = Path(self.tmpdir) / "out"
        oid = "4567deef" * 5
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        # reviews: claims 200 but returns 1 with no next page -> truncated
        fake.push_graphql(
            _reviews_response([_bot_review(oid)], total=200, has_next=False, commit_count=0)
        )
        fake.push_graphql(_threads_response([]))
        fake.push_api([_commit_page([])])

        gh = _new_gh(fake)

        rc = _quiet_run(
            pr_numbers=[200],
            out_dir=out,
            min_threads=0,
            gh=gh,
        )
        self.assertEqual(rc, 1)
        # pr200.json must NOT be written (partial data)
        self.assertFalse((out / "pr200.json").exists())

    def test_exit_1_on_truncated_threads(self) -> None:
        """Returns exit code 1 when threads pagination is truncated."""
        out = Path(self.tmpdir) / "out"
        oid = "5678efgh" * 5
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        # threads: claims 10 but returns 1 with no next page -> truncated
        fake.push_graphql(
            _threads_response([_thread_node("T1", oid=oid)], total=10, has_next=False)
        )
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[10], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 1)
        self.assertFalse((out / "pr10.json").exists())

    def test_exit_1_on_truncated_comments(self) -> None:
        """Returns exit code 1 when per-thread comment count is truncated."""
        out = Path(self.tmpdir) / "out"
        oid = "6789fghi" * 5
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        fake.push_graphql(_reviews_response([_bot_review(oid)], commit_count=1))
        # Thread claims 5 comments but only has 1
        thread = _thread_node("T_short", oid=oid, comment_total=5)
        fake.push_graphql(_threads_response([thread]))
        fake.push_api([_commit_page([(oid, "fix")])])

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[11], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 1)

    def test_summary_sorted_by_threads_desc(self) -> None:
        """summary.json rows are sorted by thread count descending."""
        out = Path(self.tmpdir) / "out"
        oid_a = "aaaaaaaa" * 5
        oid_b = "bbbbbbbb" * 5

        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]

        # PR 1: 2 threads
        _setup_pr(
            fake,
            reviews=[_bot_review(oid_a)],
            threads=[_thread_node("T1", oid=oid_a), _thread_node("T2", oid=oid_a)],
            commits=[(oid_a, "fix a")],
        )

        # PR 2: 1 thread
        _setup_pr(
            fake,
            reviews=[_bot_review(oid_b)],
            threads=[_thread_node("T3", oid=oid_b)],
            commits=[(oid_b, "fix b")],
        )

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[1, 2], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(len(summary), 2)
        self.assertGreaterEqual(summary[0]["threads"], summary[1]["threads"])

    def test_later_share_calculation(self) -> None:
        """later_share = later_threads / total_threads."""
        out = Path(self.tmpdir) / "out"
        oid0 = "cccccccc" * 5
        oid1 = "dddddddd" * 5

        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        _setup_pr(
            fake,
            reviews=[
                _bot_review(oid0, submitted_at="2024-01-01T00:00:00Z"),
                _bot_review(oid1, submitted_at="2024-01-02T00:00:00Z"),
            ],
            threads=[
                _thread_node("T_r0", oid=oid0),  # round 0
                _thread_node("T_r1a", oid=oid1),  # round 1 (later)
                _thread_node("T_r1b", oid=oid1),  # round 1 (later)
            ],
            commits=[(oid0, "r0"), (oid1, "r1")],
        )

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[5], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        row = summary[0]
        self.assertEqual(row["round0_threads"], 1)
        self.assertEqual(row["later_threads"], 2)
        self.assertAlmostEqual(row["later_share"], 2 / 3, places=2)

    def test_unplaced_threads_not_in_round0_or_later(self) -> None:
        """Threads with round=None are unplaced, not counted in round0 or later."""
        out = Path(self.tmpdir) / "out"
        oid0 = "eeeeeeee" * 5
        oid_unplaced = "12345678" * 5

        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        _setup_pr(
            fake,
            reviews=[_bot_review(oid0)],
            threads=[
                _thread_node("T_r0", oid=oid0),  # round 0
                _thread_node("T_unplaced", oid=oid_unplaced),  # unplaced
            ],
            commits=[(oid0, "fix")],
        )

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[6], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        row = summary[0]
        self.assertEqual(row["threads"], 2)
        self.assertEqual(row["round0_threads"], 1)
        self.assertEqual(row["later_threads"], 0)
        self.assertEqual(row["unplaced_threads"], 1)
        # later_share is computed from total_threads, not (round0+later)
        self.assertEqual(row["later_share"], 0.0)

    def test_review_bodies_in_summary(self) -> None:
        """review_bodies counts bot reviews with non-empty body."""
        out = Path(self.tmpdir) / "out"
        oid = "ffffffff" * 5
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        _setup_pr(
            fake,
            reviews=[
                _bot_review(oid, body="Summary here"),
                _bot_review(oid, body="Another summary"),
                _bot_review(oid, body=""),  # empty body, not counted
            ],
            threads=[_thread_node("T1", oid=oid)],
            commits=[(oid, "fix")],
        )

        gh = _new_gh(fake)
        rc = _quiet_run(pr_numbers=[7], out_dir=out, min_threads=0, gh=gh)
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary[0]["review_bodies"], 2)

    def test_commit_headlines_from_rest(self) -> None:
        """Round entries use commit headlines fetched via REST."""
        out = Path(self.tmpdir) / "out"
        oid = "eeeeeeee" * 5
        fake = FakeGhTransport()
        fake.responses["repo_view"] = [_proc(stdout="owner/repo\n")]
        _setup_pr(
            fake,
            reviews=[_bot_review(oid)],
            threads=[_thread_node("T1", oid=oid)],
            commits=[(oid, "feat: the real headline")],
        )

        gh = _new_gh(fake)
        self.assertEqual(_quiet_run(pr_numbers=[1], out_dir=out, min_threads=0, gh=gh), 0)

        pr_data = json.loads((out / "pr1.json").read_text())
        self.assertEqual(pr_data["rounds"][0]["headline"], "feat: the real headline")


# ---------------------------------------------------------------------------
# Housekeeping, commits, reviews pagination
# ---------------------------------------------------------------------------


class TestRunHousekeeping(TempDirMixin, unittest.TestCase):
    def _out(self) -> Path:
        out = Path(self.tmpdir) / "out"
        out.mkdir()
        return out

    def test_stale_summary_deleted_when_run_fails(self) -> None:
        """A failed run in a reused --out-dir must not leave the last good summary."""
        out = self._out()
        (out / "summary.json").write_text('[{"pr": 1, "threads": 99}]')
        fake = FakeGhTransport()
        fake.push_graphql_error("not found")
        rc, _, err = _run_captured(pr_numbers=[99], out_dir=out, min_threads=0, gh=_new_gh(fake))
        self.assertEqual(rc, 1)
        self.assertIn("PR #99 failed", err)
        self.assertFalse((out / "summary.json").exists())

    def test_stale_pr_file_removed_when_pr_is_truncated(self) -> None:
        out = self._out()
        (out / "pr200.json").write_text('{"pr": 200, "threads": []}')
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review("a" * 40)], total=5, commit_count=0))
        fake.push_graphql(_threads_response([]))
        fake.push_api([_commit_page([])])
        rc, _, err = _run_captured(pr_numbers=[200], out_dir=out, min_threads=0, gh=_new_gh(fake))
        self.assertEqual(rc, 1)
        self.assertIn("PR #200 pagination was truncated (reviews)", err)
        self.assertFalse((out / "pr200.json").exists())

    def test_commit_api_failure_reports_as_api_failure(self) -> None:
        """A GhError from the REST commits call is an API failure, not truncation."""
        out = self._out()
        fake = FakeGhTransport()
        fake.push_graphql(_reviews_response([_bot_review("b" * 40)], commit_count=1))
        fake.push_api_error("HTTP 502: Bad Gateway")
        rc, _, err = _run_captured(pr_numbers=[5], out_dir=out, min_threads=0, gh=_new_gh(fake))
        self.assertEqual(rc, 1)
        self.assertIn("PR #5 failed: HTTP 502: Bad Gateway", err)
        self.assertNotIn("truncated", err)

    def test_summary_reports_other_bot_reviews(self) -> None:
        out = self._out()
        oid = "c" * 40
        fake = FakeGhTransport()
        _setup_pr(
            fake,
            reviews=[
                _bot_review(oid),
                _other_bot_review(oid),
                _other_bot_review(oid, login="github-actions"),
            ],
            threads=[_thread_node("T1", oid=oid)],
            commits=[(oid, "fix")],
        )
        rc, stdout, _ = _run_captured(pr_numbers=[3], out_dir=out, min_threads=0, gh=_new_gh(fake))
        self.assertEqual(rc, 0)
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(summary[0]["other_bot_reviews"], 2)
        self.assertEqual(summary[0]["bot_rounds"], 1)
        self.assertEqual(json.loads(stdout), summary)
        pr = json.loads((out / "pr3.json").read_text())
        self.assertIn("original_line", pr["threads"][0])

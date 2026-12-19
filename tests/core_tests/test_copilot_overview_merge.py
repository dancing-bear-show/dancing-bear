"""Copilot ccr-overview-v2 parser: stale-fetch guard, newest block, drift merge, and cross-review identity."""

from __future__ import annotations

import argparse
import unittest

from core.copilot_overview import OVERVIEW_MARKER, parse_overview
from tests.core_tests.copilot_overview_helpers import (
    _badge,
    _body,
    _linked,
    _review,
    _section,
    _thread,
    _unlinked,
)


class TestStaleFetchGuard(unittest.TestCase):
    """A threads.json with no review_bodies key cannot answer the question.

    Its parse would return present:false — identical to a PR that genuinely
    has no Copilot overview — so the CLI refuses rather than reporting a
    clean result from a file that was never asked to carry review bodies.
    """

    def _run(self, payload: dict) -> tuple[int, str]:
        import json
        import tempfile
        from pathlib import Path

        from core.cli_errors import CLIError
        from workflow.cli_dispatch_review import _cmd_parse_overview

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "threads.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            args = argparse.Namespace(
                threads_json=str(path),
                pr_number="1",
                out_path=str(Path(tmp) / "out.json"),
                all_claude_reviews=False,
            )
            try:
                return _cmd_parse_overview(args), ""
            except CLIError as exc:
                return int(exc.code), str(exc)

    def test_missing_review_bodies_key_is_refused(self):
        code, message = self._run({"pr_number": "1", "threads": []})

        self.assertNotEqual(code, 0)
        self.assertIn("review_bodies", message)

    def test_empty_review_bodies_list_is_accepted(self):
        """A human-only PR is the common case, not a failure."""
        code, _ = self._run({"pr_number": "1", "threads": [], "review_bodies": []})

        self.assertEqual(code, 0)


class TestNewestBlock(unittest.TestCase):
    """The fragment documents these fields, so the parser must emit them."""

    def _verdict_body(self, verdict: str) -> str:
        return "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                f"### {verdict}",
                "",
                "**Findings:** 1 <picture></picture>",
                "",
                _section("Open", 1, _linked("111", "X")),
                _section("Resolved since last review", 2, _linked("222", "Y")),
            ]
        )

    def test_verdict_is_extracted_without_the_status_emoji(self):
        out = parse_overview(
            [_review(self._verdict_body("🟡 Changes recommended"))],
            [_thread("A", 111), _thread("B", 222)],
        )

        self.assertEqual(out["newest"]["verdict"], "Changes recommended")

    def test_verdict_without_an_emoji_is_unchanged(self):
        out = parse_overview(
            [_review(self._verdict_body("Looks good"))],
            [_thread("A", 111), _thread("B", 222)],
        )

        self.assertEqual(out["newest"]["verdict"], "Looks good")

    def test_section_counts_come_from_the_overview_not_the_parse(self):
        """These are what the overview CLAIMS each section holds."""
        out = parse_overview(
            [_review(self._verdict_body("🟢 Approved"))],
            [_thread("A", 111), _thread("B", 222)],
        )

        self.assertEqual(
            out["newest"]["sections"],
            {"Open": 1, "Resolved since last review": 2},
        )


class TestDriftMerge(unittest.TestCase):
    def test_newer_body_wins_when_lines_drift(self):
        """The merged finding is the one triage and the fixer act on."""
        older = _review(
            _body(
                _section("Previously missed", 1, _unlinked("Same", "a.py", 100, text="OLD BODY"))
            ),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Open", 1, _unlinked("Same", "a.py", 140, text="NEW BODY"))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        entry = next(v for v in out["findings"].values() if not v["linked"])
        self.assertEqual(entry["line"], 140)
        self.assertIn("NEW BODY", entry["body"])
        self.assertNotIn("OLD BODY", entry["body"])
        self.assertTrue(entry["previously_missed"])

    def test_titleless_findings_in_one_file_are_not_merged(self):
        """(path, "") is no identity: two unrelated findings would collapse."""
        titleless = (
            "<details>\n"
            f"<summary>{_badge('Medium')}</summary>\n"
            "\n`src/foo.py:{line}`\n\n{text}\n</details>"
        )
        older = _review(
            _body(
                _section("Previously missed", 1, titleless.format(line=10, text="Issue about A"))
            ),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(
                _section("Previously missed", 1, titleless.format(line=20, text="Issue about B"))
            ),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        bodies = sorted(v["body"] for v in out["findings"].values())
        self.assertEqual(bodies, ["Issue about A", "Issue about B"])

    def test_same_title_findings_from_one_review_are_not_merged(self):
        """Drift is cross-review; side-by-side findings are distinct."""
        review = _review(
            _body(
                _section(
                    "Previously missed",
                    2,
                    _unlinked("Same", "a.py", 10, text="first"),
                    _unlinked("Same", "a.py", 30, text="second"),
                )
            )
        )

        out = parse_overview([review], [])

        self.assertEqual(len(out["findings"]), 2)


class TestCrossReviewIdentity(unittest.TestCase):
    """path:line is a location, not an identity."""

    def test_new_finding_on_an_old_line_does_not_take_over(self):
        """A fix frees a line; the next finding lands there. The newcomer must
        neither erase the old finding nor inherit its history."""
        older = _review(
            _body(
                _section(
                    "Previously missed",
                    1,
                    _unlinked("Missing null check", "src/a.py", 10, text="old"),
                )
            ),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Open", 1, _unlinked("SQL injection risk", "src/a.py", 10, text="new"))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        old = out["findings"]["unlinked:src/a.py:10"]
        new = out["findings"]["unlinked:src/a.py:10#2"]
        self.assertEqual(old["title"], "Missing null check")
        self.assertTrue(old["previously_missed"])
        self.assertEqual(new["title"], "SQL injection risk")
        self.assertEqual(new["sections"], ["Open"])
        self.assertFalse(new["previously_missed"])
        self.assertEqual(out["previously_missed"], ["unlinked:src/a.py:10"])

    def test_ids_do_not_depend_on_listing_order(self):
        def review(order, review_id, stamp):
            blocks = {
                "A": _unlinked("Alpha", "src/a.py", 10, text="alpha"),
                "B": _unlinked("Beta", "src/a.py", 10, text="beta"),
            }
            return _review(
                _body(_section("Previously missed", 2, *(blocks[k] for k in order))),
                review_id=review_id,
                submitted_at=stamp,
            )

        out = parse_overview(
            [review("AB", 1, "2026-09-22T22:00:00Z"), review("BA", 2, "2026-09-22T23:00:00Z")], []
        )

        titles = {k: v["title"] for k, v in out["findings"].items()}
        self.assertEqual(
            titles, {"unlinked:src/a.py:10": "Alpha", "unlinked:src/a.py:10#2": "Beta"}
        )
        self.assertEqual(out["findings"]["unlinked:src/a.py:10"]["body"], "alpha")


class TestCurrentAndStaleUnlinked(unittest.TestCase):
    """current, prior_same_path, and stale_unlinked fields."""

    def test_finding_from_newest_review_is_current(self):
        """A finding whose source_review_id equals the newest review is current."""
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Old concern", "src/a.py", 10))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Previously missed", 1, _unlinked("New concern", "src/b.py", 20))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        self.assertTrue(out["findings"]["unlinked:src/b.py:20"]["current"])
        self.assertFalse(out["findings"]["unlinked:src/a.py:10"]["current"])

    def test_stale_unlinked_contains_non_current_unlinked_ids(self):
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Old concern", "src/a.py", 10))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Previously missed", 1, _unlinked("New concern", "src/b.py", 20))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        self.assertEqual(out["stale_unlinked"], ["unlinked:src/a.py:10"])

    def test_linked_finding_is_never_stale_unlinked(self):
        older = _review(
            _body(_section("Open", 1, _linked("111", "X"))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Open", 1, _linked("222", "Y"))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [_thread("A", 111), _thread("B", 222)])

        self.assertEqual(out["stale_unlinked"], [])
        # Older linked finding is not current (came from review_id=1, newest is 2)
        # but it is linked, so it must never appear in stale_unlinked.
        self.assertFalse(out["findings"]["111"]["current"])
        self.assertNotIn("111", out["stale_unlinked"])

    def test_prior_same_path_joins_protected_path_findings(self):
        """A protected path is withheld from `path`, but still links repeats."""
        older = _review(
            _body(
                _section("Previously missed", 1, _unlinked("Old title", ".claude/hooks/a:b.sh", 10))
            ),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(
                _section("Previously missed", 1, _unlinked("New title", ".claude/hooks/a:b.sh", 20))
            ),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        current = out["findings"]["unlinked:.claude/hooks/a:b.sh:20"]
        self.assertIsNone(current["path"])
        self.assertEqual(current["prior_same_path"], ["unlinked:.claude/hooks/a:b.sh:10"])

    def test_colon_in_protected_path_does_not_join_different_files(self):
        """Paths are matched whole, never recovered by splitting the id on ':'."""
        older = _review(
            _body(
                _section("Previously missed", 1, _unlinked("Old title", ".claude/hooks/a:b.sh", 10))
            ),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(
                _section("Previously missed", 1, _unlinked("New title", ".claude/hooks/a:c.sh", 20))
            ),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        current = out["findings"]["unlinked:.claude/hooks/a:c.sh:20"]
        self.assertEqual(current["prior_same_path"], [])

    def test_prior_same_path_joins_stale_unlinked_on_matching_path(self):
        """A current unlinked finding with the same path as a stale one carries
        the stale id in prior_same_path — even if the title changed."""
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Old title", "src/a.py", 10))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Previously missed", 1, _unlinked("New title", "src/a.py", 20))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        current_id = "unlinked:src/a.py:20"
        stale_id = "unlinked:src/a.py:10"
        self.assertIn(current_id, out["findings"])
        self.assertIn(stale_id, out["findings"])
        self.assertTrue(out["findings"][current_id]["current"])
        self.assertFalse(out["findings"][stale_id]["current"])
        self.assertEqual(out["findings"][current_id]["prior_same_path"], [stale_id])
        self.assertEqual(out["findings"][stale_id]["prior_same_path"], [])
        self.assertEqual(out["stale_unlinked"], [stale_id])

    def test_prior_same_path_empty_for_different_path(self):
        """A stale finding on a DIFFERENT path does not appear in prior_same_path."""
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Old concern", "src/other.py", 5))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Previously missed", 1, _unlinked("New concern", "src/a.py", 20))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        self.assertEqual(out["findings"]["unlinked:src/a.py:20"]["prior_same_path"], [])

    def test_finding_re_listed_in_newest_stays_current(self):
        """A finding that was in review_id=1 and also in review_id=2 is current."""
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Persistent bug", "src/a.py", 10))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Previously missed", 1, _unlinked("Persistent bug", "src/a.py", 10))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [])

        # After drift-merge, there is one entry; it comes from review_id=2.
        self.assertEqual(len([f for f in out["findings"].values() if not f["linked"]]), 1)
        entry = out["findings"]["unlinked:src/a.py:10"]
        self.assertTrue(entry["current"])
        self.assertEqual(out["stale_unlinked"], [])

    def test_absent_overview_returns_stale_unlinked_empty_list(self):
        out = parse_overview([], [])
        self.assertIn("stale_unlinked", out)
        self.assertEqual(out["stale_unlinked"], [])

    def test_linked_finding_current_field_reflects_newest_review(self):
        """Linked findings also carry current; it follows source_review_id."""
        older = _review(
            _body(_section("Open", 1, _linked("111", "X"))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Open", 1, _linked("222", "Y"))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )

        out = parse_overview([older, newer], [_thread("A", 111), _thread("B", 222)])

        self.assertTrue(out["findings"]["222"]["current"])
        self.assertFalse(out["findings"]["111"]["current"])

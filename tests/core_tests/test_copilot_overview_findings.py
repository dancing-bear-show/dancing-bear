"""Copilot ccr-overview-v2 parser: author gate, linked and unlinked findings, folding, and titles."""

from __future__ import annotations

import unittest

from core.copilot_overview import is_copilot_overview, parse_overview
from core.github.authors import normalize_login
from core.overview_paths import (
    strip_zwsp,
)
from tests.core_tests.copilot_overview_helpers import (
    ZWSP,
    _body,
    _linked,
    _review,
    _section,
    _thread,
    _unlinked,
)


class TestAuthorGate(unittest.TestCase):
    """Only Copilot's own overview may steer triage."""

    def test_copilot_bot_body_is_accepted(self):
        self.assertTrue(is_copilot_overview(_review(_body())))

    def test_rest_bot_suffix_is_accepted(self):
        review = _review(_body(), author="copilot-pull-request-reviewer[bot]")
        self.assertTrue(is_copilot_overview(review))

    def test_human_body_with_marker_is_rejected(self):
        """A human pasting the marker must not become authoritative."""
        review = _review(_body(), author="some-person", author_kind="human")
        self.assertFalse(is_copilot_overview(review))

    def test_other_bot_with_marker_is_rejected(self):
        review = _review(_body(), author="github-actions", author_kind="bot")
        self.assertFalse(is_copilot_overview(review))

    def test_body_without_marker_is_rejected(self):
        self.assertFalse(is_copilot_overview(_review("LGTM")))

    def test_human_account_using_the_copilot_login_is_rejected(self):
        """Both halves of the gate are load-bearing, not just the login.

        A login check alone would accept this. author_kind comes from the API's
        own account type, which a user-controlled display name cannot forge.
        """
        review = _review(_body(), author="copilot-pull-request-reviewer", author_kind="human")
        self.assertFalse(is_copilot_overview(review))

    def test_a_human_review_never_reaches_the_findings_map(self):
        """End-to-end: a forged body must not steer triage."""
        forged = _review(
            _body(_section("Open", 1, _linked("111", "Reopen this"))),
            author="attacker",
            author_kind="human",
        )
        out = parse_overview([forged], [_thread("PRRT_a", 111)])

        self.assertFalse(out["present"])
        self.assertEqual(out["findings"], {})

    def test_author_kind_is_matched_exactly(self):
        """The fetch fragment writes lowercase "bot"; nothing else passes."""
        for kind in ("Bot", "BOT", " bot", "bot "):
            with self.subTest(kind=kind):
                self.assertFalse(is_copilot_overview(_review(_body(), author_kind=kind)))

    def test_bot_suffix_is_stripped_only_in_its_exact_form(self):
        """GitHub spells it `[bot]`; a case variant is a different login."""
        for login in (
            "copilot-pull-request-reviewer[Bot]",
            "copilot-pull-request-reviewer[BOT]",
            "Copilot-Pull-Request-Reviewer",
        ):
            with self.subTest(login=login):
                self.assertFalse(is_copilot_overview(_review(_body(), author=login)))
        self.assertEqual(normalize_login("x[Bot]"), "x[Bot]")

    def test_normalize_login_strips_only_bot_suffix(self):
        self.assertEqual(normalize_login("x[bot]"), "x")
        self.assertEqual(normalize_login("x"), "x")
        self.assertEqual(normalize_login(None), "")


class TestLinkedFindings(unittest.TestCase):
    def test_linked_finding_joins_to_its_thread(self):
        body = _body(_section("Open", 1, _linked("111", "Fix the thing")))
        out = parse_overview([_review(body)], [_thread("PRRT_a", 111)], pr_number="1")

        self.assertTrue(out["present"])
        self.assertEqual(out["findings"]["111"]["thread_id"], "PRRT_a")
        self.assertTrue(out["findings"]["111"]["resolvable"])
        self.assertEqual(out["findings"]["111"]["severity"], "High")
        self.assertEqual(out["cited_not_found"], [])

    def test_citation_to_a_reply_inside_a_thread_is_found(self):
        """An anchor may name a reply, not the opening comment."""
        body = _body(_section("Open", 1, _linked("222", "Nested")))
        out = parse_overview([_review(body)], [_thread("PRRT_a", 111, 222)])

        self.assertEqual(out["findings"]["222"]["thread_id"], "PRRT_a")
        self.assertEqual(out["cited_not_found"], [])

    def test_uncited_citation_is_reported(self):
        body = _body(_section("Open", 1, _linked("999", "Missing")))
        out = parse_overview([_review(body)], [_thread("PRRT_a", 111)])

        self.assertEqual(len(out["cited_not_found"]), 1)
        self.assertEqual(out["cited_not_found"][0]["database_id"], "999")
        self.assertFalse(out["findings"]["999"]["resolvable"])

    def test_nested_details_do_not_leak_across_sections(self):
        """A whole-body regex attributes findings to the wrong section."""
        body = _body(
            _section("Open", 1, _linked("111", "Still open")),
            _section("Resolved since last review", 1, _linked("222", "Done")),
        )
        out = parse_overview([_review(body)], [_thread("PRRT_a", 111), _thread("PRRT_b", 222)])

        self.assertEqual(out["findings"]["111"]["section"], "Open")
        self.assertEqual(out["findings"]["222"]["section"], "Resolved since last review")


class TestUnlinkedFindings(unittest.TestCase):
    """Findings with no anchor and no thread anywhere on the PR."""

    def test_unlinked_finding_is_parsed(self):
        body = _body(
            _section("Previously missed", 1, _unlinked("Bad guard", "src/workflow/linter.py", 408))
        )
        out = parse_overview([_review(body)], [])

        key = "unlinked:src/workflow/linter.py:408"
        self.assertIn(key, out["findings"])
        entry = out["findings"][key]
        self.assertFalse(entry["linked"])
        self.assertFalse(entry["resolvable"])
        self.assertIsNone(entry["thread_id"])
        self.assertEqual(entry["severity"], "Medium")
        self.assertEqual(entry["title"], "Bad guard")
        self.assertTrue(entry["previously_missed"])

    def test_zero_width_spaces_are_stripped_from_paths(self):
        body = _body(_section("Previously missed", 1, _unlinked("T", "a/b/c.py", 10)))
        out = parse_overview([_review(body)], [])

        path = out["findings"]["unlinked:a/b/c.py:10"]["path"]
        self.assertNotIn(ZWSP, path)
        self.assertEqual(path, "a/b/c.py")

    def test_unlinked_findings_are_not_reported_as_uncited(self):
        """They have no thread by construction; flagging them trains readers to ignore the field."""
        body = _body(_section("Previously missed", 1, _unlinked("T", "a.py", 1)))
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["cited_not_found"], [])

    def test_strip_zwsp_helper(self):
        self.assertEqual(strip_zwsp(f"a{ZWSP}b"), "ab")


class TestFileIds(unittest.TestCase):
    def test_sanitised_ids_that_would_collide_stay_distinct(self):
        """`a/b.py` and `a-b.py` sanitise identically; the hash separates them."""
        body = _body(
            _section(
                "Previously missed",
                2,
                _unlinked("One", "a/b.py", 10),
                _unlinked("Two", "a-b.py", 10),
            )
        )
        out = parse_overview([_review(body)], [])

        file_ids = [v["file_id"] for v in out["findings"].values()]
        self.assertEqual(len(file_ids), 2)
        self.assertEqual(len(set(file_ids)), 2, "file_ids must not collide")

    def test_file_id_is_filename_safe(self):
        body = _body(_section("Open", 1, _unlinked("T", "a/b.py", 3)))
        out = parse_overview([_review(body)], [])

        for value in out["findings"].values():
            self.assertNotIn("/", value["file_id"])
            self.assertNotIn(":", value["file_id"])


class TestFold(unittest.TestCase):
    def test_newest_review_wins_the_section(self):
        older = _review(
            _body(_section("Open", 1, _linked("111", "X"))),
            review_id=1,
            submitted_at="2026-09-22T22:17:00Z",
        )
        newer = _review(
            _body(_section("Resolved since last review", 1, _linked("111", "X"))),
            review_id=2,
            submitted_at="2026-09-22T22:32:00Z",
        )
        out = parse_overview([older, newer], [_thread("PRRT_a", 111)])

        self.assertEqual(out["findings"]["111"]["section"], "Resolved since last review")
        self.assertEqual(
            sorted(out["findings"]["111"]["sections"]),
            ["Open", "Resolved since last review"],
        )

    def test_identical_timestamps_break_on_review_id(self):
        same = "2026-09-22T22:17:00Z"
        a = _review(_body(_section("Open", 1, _linked("111", "X"))), review_id=1, submitted_at=same)
        b = _review(
            _body(_section("Resolved since last review", 1, _linked("111", "X"))),
            review_id=2,
            submitted_at=same,
        )
        out = parse_overview([b, a], [_thread("PRRT_a", 111)])

        self.assertEqual(out["findings"]["111"]["section"], "Resolved since last review")

    def test_previously_missed_survives_later_resolution(self):
        older = _review(
            _body(_section("Previously missed", 1, _linked("111", "X"))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Resolved since last review", 1, _linked("111", "X"))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )
        out = parse_overview([older, newer], [_thread("PRRT_a", 111)])

        self.assertTrue(out["findings"]["111"]["previously_missed"])
        self.assertIn("111", out["previously_missed"])

    def test_source_timestamp_is_per_finding_not_global(self):
        """A later review that omits a finding must not restamp it."""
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

        self.assertEqual(out["findings"]["111"]["source_submitted_at"], "2026-09-22T22:00:00Z")
        self.assertEqual(out["findings"]["222"]["source_submitted_at"], "2026-09-22T23:00:00Z")
        self.assertEqual(out["newest"]["review_id"], 2)

    def test_line_drift_does_not_split_one_unlinked_finding(self):
        """A fix round moves the cited line; the history must stay together."""
        older = _review(
            _body(_section("Previously missed", 1, _unlinked("Same title", "a.py", 100))),
            review_id=1,
            submitted_at="2026-09-22T22:00:00Z",
        )
        newer = _review(
            _body(_section("Open", 1, _unlinked("Same title", "a.py", 140))),
            review_id=2,
            submitted_at="2026-09-22T23:00:00Z",
        )
        out = parse_overview([older, newer], [])

        unlinked = [v for v in out["findings"].values() if not v["linked"]]
        self.assertEqual(len(unlinked), 1, "line drift must not create a second entry")
        self.assertTrue(unlinked[0]["previously_missed"])
        self.assertEqual(unlinked[0]["line"], 140)


class TestSectionMatching(unittest.TestCase):
    def test_dismissed_section_is_not_previously_missed(self):
        """ "Dismissed" contains "missed" but inverts the meaning."""
        body = _body(_section("Dismissed", 1, _linked("111", "X")))
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertFalse(out["findings"]["111"]["previously_missed"])
        self.assertEqual(out["previously_missed"], [])

    def test_previously_missed_still_matches(self):
        body = _body(_section("Previously missed", 1, _linked("111", "X")))
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertTrue(out["findings"]["111"]["previously_missed"])


class TestSameLineFindings(unittest.TestCase):
    def test_two_findings_on_one_line_both_survive(self):
        """The second must not overwrite the first — status stays ok, so
        nothing else would ever reveal the loss."""
        review = _review(
            _body(
                _section(
                    "Previously missed",
                    2,
                    _unlinked("Missing docstring", "src/foo.py", 10, text="first issue"),
                    _unlinked("Missing docstring", "src/foo.py", 10, text="second issue"),
                )
            )
        )

        out = parse_overview([review], [])

        self.assertEqual(
            sorted(out["findings"]),
            ["unlinked:src/foo.py:10", "unlinked:src/foo.py:10#2"],
        )
        bodies = sorted(v["body"] for v in out["findings"].values())
        self.assertEqual(bodies, ["first issue", "second issue"])
        file_ids = {v["file_id"] for v in out["findings"].values()}
        self.assertEqual(len(file_ids), 2)

    def test_ids_are_stable_when_a_later_review_repeats_the_pair(self):
        pair = _section(
            "Previously missed",
            2,
            _unlinked("Missing docstring", "src/foo.py", 10, text="first issue"),
            _unlinked("Missing docstring", "src/foo.py", 10, text="second issue"),
        )
        older = _review(_body(pair), review_id=1, submitted_at="2026-09-22T22:00:00Z")
        newer = _review(_body(pair), review_id=2, submitted_at="2026-09-22T23:00:00Z")

        out = parse_overview([older, newer], [])

        self.assertEqual(len(out["findings"]), 2)


class TestBracketTitles(unittest.TestCase):
    def test_title_containing_brackets_is_parsed(self):
        """`list[str]` in a title must not end the capture at the first `]`."""
        body = _body(
            _section(
                "Open",
                2,
                _linked("444", "Handle `list[str]` return type"),
                _linked("445", "Plain title"),
            ),
            claimed=2,
        )

        out = parse_overview([_review(body)], [_thread("A", 444), _thread("B", 445)])

        self.assertEqual(out["findings"]["444"]["title"], "Handle `list[str]` return type")
        self.assertEqual(out["findings"]["444"]["thread_id"], "A")
        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "ok")


class TestNullThreadCitation(unittest.TestCase):
    def test_citation_landing_on_a_null_thread_entry_is_not_resolvable(self):
        """Review bodies and issue comments carry thread_id: null.

        A citation matching a comment inside one of those has no thread to
        reply to or resolve. Indexing it anyway yields thread_id "None" and
        resolvable: true — a resolve stage would then act on nothing.
        """
        body = _body(_section("Open", 1, _linked("111", "X")))
        threads = [{"thread_id": None, "comments": [{"database_id": 111}]}]

        out = parse_overview([_review(body)], threads)

        entry = out["findings"]["111"]
        self.assertIsNone(entry["thread_id"])
        self.assertFalse(entry["resolvable"])
        self.assertEqual([c["database_id"] for c in out["cited_not_found"]], ["111"])


class TestThreadsNotCited(unittest.TestCase):
    def test_human_thread_is_listed_as_uncited(self):
        body = _body(_section("Open", 1, _linked("111", "X")))
        out = parse_overview([_review(body)], [_thread("A", 111), _thread("B", 222)])

        self.assertEqual(out["threads_not_cited"], ["B"])

    def test_null_thread_ids_do_not_crash_the_sort(self):
        """threads.json carries review bodies and issue comments with no id.

        The fetch fragment documents `thread_id: null` for those, and sorting
        None against a str raises TypeError — a guaranteed crash on any real
        payload that has one alongside an uncited thread.
        """
        body = _body(_section("Open", 1, _linked("111", "X")))
        threads = [
            _thread("PRRT_a", 111),
            _thread("PRRT_b", 222),  # real thread, uncited
            {"thread_id": None, "comments": [{"database_id": 333}]},
        ]

        out = parse_overview([_review(body)], threads)

        self.assertEqual(out["threads_not_cited"], ["PRRT_b"])
        self.assertNotIn(None, out["threads_not_cited"])

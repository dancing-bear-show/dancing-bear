"""Copilot ccr-overview-v2 parser: claimed counts, shortfall, and degraded or absent overviews."""

from __future__ import annotations

import unittest

from core.copilot_overview import OVERVIEW_MARKER, parse_overview
from tests.core_tests.copilot_overview_helpers import (
    _badge,
    _body,
    _linked,
    _review,
    _section,
    _thread,
)


class TestShortfall(unittest.TestCase):
    """The only tripwire for a shape change in Copilot's HTML."""

    def test_matching_count_is_ok(self):
        body = _body(_section("Open", 1, _linked("111", "X")), claimed=1)
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["parse_shortfall"], 0)

    def test_parsing_fewer_than_claimed_flags_partial(self):
        body = _body(_section("Open", 1, _linked("111", "X")), claimed=4)
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["parse_shortfall"], 3)
        self.assertEqual(out["status"], "partial")

    def test_zero_parsed_against_a_claim_is_partial(self):
        """A shape change returns nothing; that must not read as a clean PR."""
        body = "\n".join(
            [OVERVIEW_MARKER, "**Findings:** 4 <picture></picture>", "<totally-new-markup/>"]
        )
        out = parse_overview([_review(body)], [])

        self.assertTrue(out["present"])
        self.assertEqual(out["findings"], {})
        self.assertEqual(out["parse_shortfall"], 4)
        self.assertEqual(out["status"], "partial")

    def test_unparseable_unlinked_section_flags_partial_despite_explicit_zero(self):
        """A declared 'Previously missed' block that fails to parse is a real gap.

        'Findings: None' can never produce a shortfall against Open alone —
        Copilot's headline count never covers unlinked entries in the first
        place. Comparing every declared section's own count against what
        actually parsed out of it is the only way to catch this: the block
        below declares one entry but has no severity-badge summary line, so
        nothing is recorded under it.
        """
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Findings:** None",
                "",
                "<details>",
                "<summary><strong>Previously missed (1)</strong></summary>",
                "",
                "<details>",
                "<summary>Not a real finding block</summary>",
                "some text with no path line",
                "</details>",
                "</details>",
            ]
        )
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["newest"]["findings_claimed"], 0)
        self.assertEqual(out["findings"], {})
        self.assertEqual(out["parse_shortfall"], 1)
        self.assertEqual(out["status"], "partial")

    def test_fully_parsed_non_open_section_stays_ok(self):
        """A section that parses in full must not itself trip the tripwire."""
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Findings:** 1 <picture></picture>",
                "",
                _section("Open", 1, _linked("111", "A")),
                _section("Resolved since last review", 2, _linked("222", "B"), _linked("333", "C")),
            ]
        )
        threads = [_thread(f"T{i}", d) for i, d in enumerate((111, 222, 333))]

        out = parse_overview([_review(body)], threads)

        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "ok")

    def test_two_sections_each_missing_one_entry_sums_to_two(self):
        """Gaps from separate sections are summed, not maxed.

        ``Open (1)`` and ``Previously missed (1)`` both declared but neither
        entry parses → shortfall must be 2, not 1.  A max-only implementation
        would report 1 and miss that an entire section went unread.
        """
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Findings:** None",
                "",
                "<details>",
                "<summary><strong>Open (1)</strong></summary>",
                "",
                "<details>",
                "<summary>Not a real finding block</summary>",
                "some text with no path line",
                "</details>",
                "</details>",
                "<details>",
                "<summary><strong>Previously missed (1)</strong></summary>",
                "",
                "<details>",
                "<summary>Also not a real finding block</summary>",
                "some text with no path line",
                "</details>",
                "</details>",
            ]
        )
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["findings"], {})
        self.assertEqual(out["parse_shortfall"], 2)
        self.assertEqual(out["status"], "partial")

    def test_open_header_absent_headline_and_other_section_both_sum(self):
        """Open header unparseable, headline 1, Previously missed (1) also fails.

        When the Open header is absent from ``declared_sections`` (e.g. it
        failed to parse), ``open_section_gap`` is 0.  ``open_component`` is
        then ``max(open_shortfall=1, 0) = 1``.  The ``Previously missed (1)``
        gap adds 1 more → total 2.
        """
        # No <summary><strong>Open (N)</strong></summary> line, so Open is not
        # a declared section.  Headline is 1.  Previously missed (1) declared
        # but its inner block has no severity-badge summary line → nothing
        # parses out of it.
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Findings:** 1 <picture></picture>",
                "",
                "<details>",
                "<summary><strong>Previously missed (1)</strong></summary>",
                "",
                "<details>",
                "<summary>Not a real finding block</summary>",
                "some text with no path line",
                "</details>",
                "</details>",
            ]
        )
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["findings"], {})
        self.assertEqual(out["parse_shortfall"], 2)
        self.assertEqual(out["status"], "partial")

    def test_headline_and_declared_open_only_gives_one(self):
        """headline 1, declared but unparsed Open (1), no other sections → 1.

        ``open_shortfall = 1``, ``open_section_gap = 1``,
        ``open_component = max(1, 1) = 1``, ``non_open_sum = 0`` → total 1,
        not 2.  Open must not be double-counted.
        """
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Findings:** 1 <picture></picture>",
                "",
                "<details>",
                "<summary><strong>Open (1)</strong></summary>",
                "",
                "<details>",
                "<summary>Not a real finding block</summary>",
                "some text with no path line",
                "</details>",
                "</details>",
            ]
        )
        out = parse_overview([_review(body)], [])

        self.assertEqual(out["findings"], {})
        self.assertEqual(out["parse_shortfall"], 1)
        self.assertEqual(out["status"], "partial")


class TestAbsentOverview(unittest.TestCase):
    def test_human_only_pr_reports_absent_not_failed(self):
        out = parse_overview([_review("LGTM", author="p", author_kind="human")], [])

        self.assertFalse(out["present"])
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["findings"], {})
        self.assertEqual(out["previously_missed"], [])
        self.assertEqual(out["cited_not_found"], [])

    def test_no_reviews_at_all(self):
        out = parse_overview([], [])
        self.assertFalse(out["present"])


class TestClaimedCount(unittest.TestCase):
    """The headline count is a per-severity breakdown, matched to Open."""

    def _multi_severity_body(self, sections: str) -> str:
        return "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "**Findings:** 2 <picture>H</picture> · 1 <picture>M</picture>",
                "",
                sections,
            ]
        )

    def test_every_severity_count_is_summed(self):
        body = self._multi_severity_body(
            _section(
                "Open",
                3,
                _linked("111", "A"),
                _linked("222", "B"),
                _linked("333", "C"),
            )
        )
        threads = [_thread(f"T{i}", d) for i, d in enumerate((111, 222, 333))]

        out = parse_overview([_review(body)], threads)

        self.assertEqual(out["newest"]["findings_claimed"], 3)
        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "ok")

    def test_shortfall_counts_open_findings_only(self):
        """Resolved entries must not mask a missing open one."""
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "",
                "**Findings:** 3 <picture>H</picture>",
                "",
                _section("Open", 3, _linked("111", "A")),
                _section("Resolved since last review", 2, _linked("222", "B"), _linked("333", "C")),
            ]
        )
        threads = [_thread(f"T{i}", d) for i, d in enumerate((111, 222, 333))]

        out = parse_overview([_review(body)], threads)

        # Three parsed overall, but only one of them is Open against a claim
        # of three — counting all sections would have reported status "ok".
        self.assertEqual(out["parse_shortfall"], 2)
        self.assertEqual(out["status"], "partial")


class TestClaimedCountNone(unittest.TestCase):
    """**Findings:** None means zero open findings, not unknown."""

    def test_findings_none_returns_claimed_zero(self):
        body = "\n".join(
            [
                OVERVIEW_MARKER,
                "**Findings:** None",
                _section("Open", 1, _linked("111", "A")),
            ]
        )
        out = parse_overview([_review(body)], [_thread("A", 111)])

        self.assertEqual(out["newest"]["findings_claimed"], 0)
        # shortfall = max(0, 0 - 1 open) = 0
        self.assertEqual(out["parse_shortfall"], 0)
        self.assertEqual(out["status"], "ok")

    def test_findings_none_with_real_pr436_newest_body(self):
        """The newest overview on PR #436 says 'Findings: None'."""
        import json
        from pathlib import Path

        data = json.loads(
            (Path(__file__).parent / "data" / "copilot_overview_pr436.json").read_text(
                encoding="utf-8"
            )
        )

        out = parse_overview(data["review_bodies"], data["threads"], pr_number="436")

        # newest is review 5346472260 which says "Findings: None"
        self.assertEqual(out["newest"]["findings_claimed"], 0)
        self.assertEqual(out["status"], "ok")

    def test_garbage_findings_line_returns_none(self):
        body = "\n".join([OVERVIEW_MARKER, "**Findings:** ???"])
        out = parse_overview([_review(body)], [])

        self.assertIsNone(out["newest"]["findings_claimed"])

    def test_findings_none_case_insensitive(self):
        for text in ("None", "NONE", "none", "NoNe"):
            with self.subTest(text=text):
                body = "\n".join([OVERVIEW_MARKER, f"**Findings:** {text}"])
                out = parse_overview([_review(body)], [])
                self.assertEqual(
                    out["newest"]["findings_claimed"], 0, f"Expected 0 for 'Findings: {text}'"
                )


class TestDegradedOverview(unittest.TestCase):
    """The shape Copilot posts when its full suite fails, as seen on PR #400."""

    def _degraded(self) -> str:
        return "\n".join(
            [
                "> [!NOTE]",
                "> Copilot was unable to run its full agentic suite in this review.",
                "",
                OVERVIEW_MARKER,
                "",
                "## Copilot review overview",
                "",
                "**Review effort:** Lite  ",
                f"**Findings:** 2 {_badge('High')} · 1 {_badge('Medium')}",
                "",
                _section(
                    "Open",
                    3,
                    _linked("111", "A", "High"),
                    _linked("222", "B", "High"),
                    _linked("333", "C", "Medium"),
                ),
            ]
        )

    def test_note_before_marker_and_no_verdict_still_parses(self):
        threads = [_thread(f"T{i}", d) for i, d in enumerate((111, 222, 333))]

        out = parse_overview([_review(self._degraded())], threads)

        self.assertTrue(out["present"])
        self.assertIsNone(out["newest"]["verdict"])
        self.assertEqual(out["newest"]["findings_claimed"], 3)
        self.assertEqual(out["newest"]["sections"], {"Open": 3})
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(out["findings"]), 3)

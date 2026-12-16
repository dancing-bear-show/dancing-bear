"""claims.match: every pass matches what it should and nothing it should not."""

from __future__ import annotations

import copy
import unittest

from claims.match import MatchKind, match, swap_dm
from claims.receipts import Receipt
from tests.claims_tests.fixtures import GROUPS, ClaimsEnv, line, receipt


def line_ids(o: Receipt) -> list[int]:
    if o.lines is None:
        raise AssertionError("receipt is unmatched")
    return [ln.id for ln in o.lines]


def _groups_with_fallback(name: str, on: bool) -> list[dict]:
    groups = copy.deepcopy(GROUPS)
    for g in groups:
        if g["name"] == name:
            g["amount_fallback"] = on
    return groups


class MatchCase(unittest.TestCase):
    groups: list[dict] | None = None

    def setUp(self) -> None:
        env = ClaimsEnv(**({"groups": self.groups} if self.groups else {}))
        self.addCleanup(env.cleanup)
        self.cfg = env.config()

    def run_match(self, ours, lines):
        free = match(ours, lines, self.cfg)
        return free


class TestSwap(unittest.TestCase):
    def test_swap_dm(self) -> None:
        self.assertEqual(swap_dm("2026-03-07"), "2026-07-03")
        self.assertIsNone(swap_dm("2026-03-17"))


class TestExactAndSwap(MatchCase):
    def test_exact(self) -> None:
        o = receipt()
        free = self.run_match([o], [line(0, when="2026-10-04"), line(1)])
        self.assertEqual((o.kind, line_ids(o)), (MatchKind.EXACT, [1]))
        self.assertEqual(list(free), [0])

    def test_exact_needs_same_person_date_and_amount(self) -> None:
        for ln in (line(0, when="2026-10-05"), line(0, claimed=80.5)):
            with self.subTest(ln=ln):
                o = receipt()
                self.run_match([o], [ln])
                self.assertIsNone(o.lines)
        # Person differs only: not exact (the other-person pass owns this case).
        o = receipt()
        self.run_match([o], [line(0, person="Sam")])
        self.assertEqual(o.kind, MatchKind.OTHER_PERSON)

    def test_exact_rejects_a_line_differing_only_by_group(self) -> None:
        o = receipt(group="Chiro")
        free = self.run_match([o], [line(0, group="Acupuncture")])
        self.assertIsNone(o.lines)
        self.assertEqual(list(free), [0])

    def test_exact_allows_an_unclassified_side(self) -> None:
        for o, ln in (
            (receipt(group="Other"), line(0, group="Chiro")),
            (receipt(group="Chiro"), line(0, group="Other")),
        ):
            with self.subTest(receipt=o.group, line=ln.group):
                self.run_match([o], [ln])
                self.assertEqual(o.kind, MatchKind.EXACT)

    def test_dd_mm_swap(self) -> None:
        o = receipt(when="2026-03-07")
        self.run_match([o], [line(0, when="2026-07-03")])
        self.assertEqual((o.kind, o.how), (MatchKind.SWAP, "date read as DD/MM"))

    def test_swap_rejects_a_line_differing_only_by_group(self) -> None:
        o = receipt(when="2026-03-07", group="Chiro")
        free = self.run_match([o], [line(0, when="2026-07-03", group="Acupuncture")])
        self.assertIsNone(o.lines)
        self.assertEqual(list(free), [0])

    def test_swap_allows_an_unclassified_side(self) -> None:
        o = receipt(when="2026-03-07", group="Other")
        self.run_match([o], [line(0, when="2026-07-03", group="Chiro")])
        self.assertEqual(o.kind, MatchKind.SWAP)

    def test_no_swap_when_day_over_12(self) -> None:
        # The unguarded swap of 2026-03-17 is 2026-17-03; this line carries
        # exactly that string, so removing the guard makes the test fail.
        o = receipt(when="2026-03-17")
        self.run_match([o], [line(0, when="2026-17-03")])
        self.assertIsNone(o.lines)

    def test_exact_beats_other_person_for_the_same_line(self) -> None:
        mine, theirs = receipt(person="Pat"), receipt(person="Sam")
        self.run_match([theirs, mine], [line(0, person="Pat")])
        self.assertEqual(mine.kind, MatchKind.EXACT)
        self.assertIsNone(theirs.lines)


class TestOtherPerson(MatchCase):
    def test_same_group_other_person_is_filed_under(self) -> None:
        o = receipt(person="Sam")
        self.run_match([o], [line(0, person="Pat")])
        self.assertEqual((o.kind, o.how), (MatchKind.OTHER_PERSON, "FILED UNDER Pat"))

    def test_requires_same_group(self) -> None:
        o = receipt(person="Sam", group="Chiro")
        self.run_match([o], [line(0, person="Pat", group="Acupuncture")])
        self.assertIsNone(o.lines)

    def test_excludes_direct_billed_line(self) -> None:
        o = receipt(person="Sam")
        self.run_match([o], [line(0, person="Pat", direct="EXAMPLE CLINIC")])
        self.assertIsNone(o.lines)


class TestGrouped(MatchCase):
    """Positive: Pat, round 1, Chiro, 30 + 50 on a line dated 2026-10-08.

    Each negative changes exactly one thing from that.
    """

    def pair(self, **b_overrides) -> tuple:
        a = receipt(when="2026-10-01", amount=30.0)
        b = receipt(**{"when": "2026-10-08", "amount": 50.0, **b_overrides})
        return a, b

    def test_round_person_group_sum_matches_one_line(self) -> None:
        a, b = self.pair()
        self.run_match([a, b], [line(0, when="2026-10-08", claimed=80.0, paid=72.0)])
        self.assertEqual((a.kind, b.kind), (MatchKind.GROUPED, MatchKind.GROUPED))
        self.assertEqual(line_ids(a), line_ids(b))

    def test_line_dated_on_a_swapped_receipt_date(self) -> None:
        a, b = self.pair(when="2026-03-07")
        self.run_match([a, b], [line(0, when="2026-07-03", claimed=80.0)])
        self.assertEqual(a.kind, MatchKind.GROUPED)

    def test_same_sum_on_an_unrelated_date_does_not_match(self) -> None:
        a, b = self.pair()
        free = self.run_match([a, b], [line(0, when="2026-10-20", claimed=80.0)])
        self.assertIsNone(a.lines)
        self.assertIsNone(b.lines)
        self.assertEqual(list(free), [0])

    def test_cross_group_sum_does_not_match(self) -> None:
        a, b = self.pair(group="Acupuncture")
        free = self.run_match([a, b], [line(0, when="2026-10-08", claimed=80.0)])
        self.assertIsNone(a.lines)
        self.assertIsNone(b.lines)
        self.assertEqual(list(free), [0])

    def test_line_must_be_in_the_receipts_group(self) -> None:
        a, b = self.pair()
        self.run_match([a, b], [line(0, when="2026-10-08", claimed=80.0, group="Acupuncture")])
        self.assertIsNone(a.lines)

    def test_different_rounds_are_not_summed(self) -> None:
        a, b = self.pair(rnd=2)
        self.run_match([a, b], [line(0, when="2026-10-08", claimed=80.0)])
        self.assertIsNone(a.lines)

    def test_single_receipt_is_not_matched_on_amount_alone(self) -> None:
        o = receipt(when="2026-10-01", amount=80.0)
        free = self.run_match([o], [line(0, when="2026-10-20", claimed=80.0)])
        self.assertIsNone(o.lines)
        self.assertEqual(list(free), [0])

    def test_different_person_line_is_not_used(self) -> None:
        a, b = self.pair()
        self.run_match([a, b], [line(0, person="Sam", when="2026-10-08", claimed=80.0)])
        self.assertIsNone(a.lines)


class TestSplit(MatchCase):
    def test_one_receipt_two_lines(self) -> None:
        o = receipt(amount=100.0, group="Vision")
        lines = [line(0, claimed=60.0, group="Vision"), line(1, claimed=40.0, group="Vision")]
        self.run_match([o], lines)
        self.assertEqual((o.kind, sorted(line_ids(o))), (MatchKind.SPLIT, [0, 1]))

    def test_split_via_swapped_date(self) -> None:
        o = receipt(amount=100.0, group="Vision", when="2026-03-07")
        self.run_match(
            [o],
            [
                line(0, when="2026-07-03", claimed=60.0, group="Vision"),
                line(1, when="2026-07-03", claimed=40.0, group="Vision"),
            ],
        )
        self.assertEqual(o.kind, MatchKind.SPLIT)

    def test_split_does_not_cross_groups(self) -> None:
        o = receipt(amount=100.0, group="Chiro")
        self.run_match(
            [o], [line(0, claimed=60.0, group="Chiro"), line(1, claimed=40.0, group="Acupuncture")]
        )
        self.assertIsNone(o.lines)


class TestAmountDiffers(MatchCase):
    def test_fallback_group_same_day_other_amount(self) -> None:
        o = receipt(amount=300.0, group="Vision")
        self.run_match([o], [line(0, claimed=350.0, group="Vision")])
        self.assertEqual(
            (o.kind, o.how), (MatchKind.AMOUNT_DIFFERS, "AMOUNT DIFFERS: statement shows $350.00")
        )

    def test_not_for_groups_without_fallback(self) -> None:
        o = receipt(amount=80.0, group="Chiro")
        self.run_match([o], [line(0, claimed=85.0, group="Chiro")])
        self.assertIsNone(o.lines)

    def test_requires_same_person_and_date(self) -> None:
        for ln in (
            line(0, person="Sam", claimed=350.0, group="Vision"),
            line(0, when="2026-10-09", claimed=350.0, group="Vision"),
        ):
            with self.subTest(ln=ln):
                o = receipt(amount=300.0, group="Vision")
                self.run_match([o], [ln])
                self.assertIsNone(o.lines)


class TestSameDayChiroVsAcupunctureFallbackOn(MatchCase):
    groups = _groups_with_fallback("Chiro", True)

    def test_same_day_line_in_other_group_never_matches(self) -> None:
        o = receipt(amount=80.0, group="Chiro")
        free = self.run_match([o], [line(0, claimed=95.0, group="Acupuncture")])
        self.assertIsNone(o.lines)
        self.assertEqual(list(free), [0])

    def test_but_same_group_same_day_does(self) -> None:
        o = receipt(amount=80.0, group="Chiro")
        self.run_match([o], [line(0, claimed=95.0, group="Chiro")])
        self.assertEqual(o.kind, MatchKind.AMOUNT_DIFFERS)


class TestSameDayChiroVsAcupunctureFallbackOff(MatchCase):
    groups = _groups_with_fallback("Chiro", False)

    def test_same_day_line_in_other_group_never_matches(self) -> None:
        o = receipt(amount=80.0, group="Chiro")
        self.run_match([o], [line(0, claimed=95.0, group="Acupuncture")])
        self.assertIsNone(o.lines)


class TestRematchResets(MatchCase):
    def test_second_run_starts_clean(self) -> None:
        o = receipt()
        self.run_match([o], [line(0)])
        self.run_match([o], [])
        self.assertIsNone(o.lines)
        self.assertEqual(o.kind, "")


if __name__ == "__main__":
    unittest.main()

"""claims.status and claims.caps."""

from __future__ import annotations

import unittest
from datetime import date

from claims.caps import NEAR_CAP, OVER_CAP, compute_caps
from claims.match import match
from claims.status import (
    AWAITING,
    MISSING,
    NOT_MAILED,
    NOT_PAID,
    PAID,
    REDUCED,
    Outcome,
    status_of,
)
from tests.claims_tests.fixtures import TODAY, ClaimsEnv, line, receipt


class StatusCase(unittest.TestCase):
    def setUp(self) -> None:
        env = ClaimsEnv()
        self.addCleanup(env.cleanup)
        self.cfg = env.config()

    def status(self, o, lines, today: date = TODAY):
        match([o], lines, self.cfg)
        return status_of(o, self.cfg, today)


class TestMatchedStatus(StatusCase):
    def test_paid(self) -> None:
        st = self.status(receipt(), [line(0, paid=72.0)])
        self.assertEqual((st.status, st.paid, round(st.short, 2)), (PAID, 72.0, 0.0))

    def test_reduced_with_labelled_reason(self) -> None:
        st = self.status(receipt(), [line(0, paid=50.0, notes=("X01", "Z77"))])
        self.assertEqual(st.status, REDUCED)
        self.assertEqual(st.reason, "reasonable limit; Z77")
        self.assertAlmostEqual(st.short, 22.0)

    def test_within_slack_is_paid(self) -> None:
        self.assertEqual(self.status(receipt(), [line(0, paid=71.6)]).status, PAID)

    def test_overpaid_short_is_clamped_to_zero(self) -> None:
        st = self.status(receipt(), [line(0, paid=80.0)])
        self.assertEqual((st.status, st.short), (PAID, 0.0))

    def test_not_paid(self) -> None:
        self.assertEqual(self.status(receipt(), [line(0, paid=0.0)]).status, NOT_PAID)

    def test_wrong_person_suffix(self) -> None:
        st = self.status(receipt(person="Sam"), [line(0, person="Pat")])
        self.assertEqual(st.status, PAID + " - wrong person")
        self.assertTrue(st.wrong_person)

    def test_grouped_line_is_apportioned(self) -> None:
        a = receipt(when="2026-10-01", amount=20.0)
        b = receipt(when="2026-10-08", amount=60.0)
        match([a, b], [line(0, when="2026-10-08", claimed=80.0, paid=72.0)], self.cfg)
        sa, sb = status_of(a, self.cfg, TODAY), status_of(b, self.cfg, TODAY)
        self.assertAlmostEqual(sa.paid, 18.0)
        self.assertAlmostEqual(sb.paid, 54.0)
        self.assertAlmostEqual(sa.paid + sb.paid, 72.0)
        self.assertEqual((sa.status, sb.status), (PAID, PAID))

    def test_amount_differs_larger_base(self) -> None:
        # Vision: statement 350 > receipt 300, paid 315 = 90% of 350 -> Paid.
        st = self.status(
            receipt(amount=300.0, group="Vision"),
            [line(0, claimed=350.0, paid=315.0, group="Vision")],
        )
        self.assertEqual(st.status, PAID)
        # Paid 270 = 90% of the receipt, but judged against 350 -> reduced.
        st = self.status(
            receipt(amount=300.0, group="Vision"),
            [line(0, claimed=350.0, paid=270.0, group="Vision")],
        )
        self.assertEqual(st.status, REDUCED)

    def test_amount_differs_receipt_base_for_drugs(self) -> None:
        # Drugs under COB: statement lists full price 100, receipt is the 30 patient part.
        st = self.status(
            receipt(amount=30.0, group="Drugs"), [line(0, claimed=100.0, paid=27.0, group="Drugs")]
        )
        self.assertEqual(st.status, PAID)
        self.assertAlmostEqual(st.paid, 27.0)


class TestUnmatchedStatus(StatusCase):
    def test_not_mailed(self) -> None:
        self.assertEqual(self.status(receipt(rnd=3), []).status, NOT_MAILED)

    def test_missing_once_round_received(self) -> None:
        st = self.status(receipt(rnd=1, amount=80.0), [])
        self.assertEqual(st.status, MISSING)
        self.assertAlmostEqual(st.short, 72.0)

    def test_awaiting_until_resubmit_window_passes(self) -> None:
        # Round 2: mailed 2026-11-20, not received.
        self.assertEqual(self.status(receipt(rnd=2), [], today=date(2026, 12, 20)).status, AWAITING)
        self.assertEqual(self.status(receipt(rnd=2), [], today=date(2026, 12, 21)).status, MISSING)

    def test_resubmitted_in_later_round(self) -> None:
        o = receipt(rnd=1, invoice="INV-1")
        o.resub_in = 2
        st = self.status(o, [])
        self.assertEqual(st.status, "Resubmitted in s2")
        self.assertNotEqual(st.status, MISSING)


class TestCaps(StatusCase):
    def outcomes(self, receipts, lines):
        match(receipts, lines, self.cfg)
        return [Outcome(o, status_of(o, self.cfg, TODAY)) for o in receipts]

    def cap(self, rows, person="Pat", group="Chiro"):
        return next(c for c in rows if c.person == person and c.group == group)

    def test_paid_includes_direct_billed_and_flags_over_cap(self) -> None:
        lines = [
            line(0, paid=700.0, direct="EXAMPLE CLINIC", when="2026-03-01"),
            line(1, paid=250.0, when="2026-04-01"),
            line(2, paid=500.0, when="2025-12-30"),  # last year: excluded
        ]
        mailed = receipt(rnd=2, amount=100.0, when="2026-11-01")  # mailed, awaiting
        rows = compute_caps(self.cfg, lines, self.outcomes([mailed], lines), 2026)
        c = self.cap(rows)
        self.assertEqual((c.cap, c.paid, c.expected), (1000.0, 950.0, 90.0))
        self.assertEqual(c.left, -40.0)
        self.assertEqual(c.headroom, 0.0)
        self.assertEqual(c.flag, OVER_CAP)

    def test_near_cap_and_waiting(self) -> None:
        lines = [line(0, paid=880.0)]
        missing = receipt(rnd=1, amount=50.0, when="2026-10-10")
        unmailed = receipt(rnd=3, amount=50.0, when="2026-10-11")
        rows = compute_caps(self.cfg, lines, self.outcomes([missing, unmailed], lines), 2026)
        c = self.cap(rows)
        self.assertEqual(c.expected, 0.0)  # MISSING is not expected to be paid
        self.assertEqual(c.waiting, 90.0)
        self.assertEqual(c.left, 120.0)
        self.assertAlmostEqual(c.headroom, 133.33)
        self.assertEqual(c.flag, NEAR_CAP)

    def test_resubmitted_receipt_counted_once(self) -> None:
        first = receipt(rnd=1, amount=100.0, invoice="INV-1", when="2026-10-10")
        first.resub_in = 2
        again = receipt(rnd=2, amount=100.0, invoice="INV-1", when="2026-10-10")
        c = self.cap(compute_caps(self.cfg, [], self.outcomes([first, again], []), 2026))
        self.assertEqual(c.expected, 90.0)

    def test_coverage_start_window(self) -> None:
        env = ClaimsEnv(
            plan={"contract": "999999", "coverage_pct": 80, "coverage_start": "2026-08-01"}
        )
        self.addCleanup(env.cleanup)
        cfg = env.config()
        lines = [line(0, paid=300.0, when="2026-07-31"), line(1, paid=100.0, when="2026-08-01")]
        c = next(
            r
            for r in compute_caps(cfg, lines, [], 2026)
            if r.person == "Pat" and r.group == "Chiro"
        )
        self.assertEqual((c.paid, c.flag), (100.0, ""))
        self.assertEqual(c.headroom, 1125.0)

    def test_uncapped_groups_and_other_people_lines(self) -> None:
        rows = compute_caps(self.cfg, [line(0, person="Sam", paid=999.0)], [], 2026)
        self.assertNotIn("Vision", {r.group for r in rows})
        self.assertEqual(self.cap(rows).paid, 0.0)
        self.assertEqual(self.cap(rows, person="Sam").paid, 999.0)


if __name__ == "__main__":
    unittest.main()

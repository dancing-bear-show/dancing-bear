"""claims.status and claims.caps."""

from __future__ import annotations

import unittest
from datetime import date

from claims.caps import NEAR_CAP, OVER_CAP, compute_caps
from claims.match import match
from claims.receipts import Receipt, mark_resubmissions
from claims.report import ACTION_RESUBMIT, followups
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
from tests.claims_tests.fixtures import ROUNDS, TODAY, ClaimsEnv, line, receipt

COPY_DATE = "2026-10-10"


def copies(*rounds: int, dates: tuple[str, ...] = ()) -> list[Receipt]:
    """One $100 receipt (invoice A1) submitted in each of ``rounds``, resubmissions marked."""
    rows = [
        receipt(rnd=n, amount=100.0, invoice="A1", when=dates[i] if dates else COPY_DATE)
        for i, n in enumerate(rounds)
    ]
    mark_resubmissions(rows)
    return rows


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

    def test_late_paid_original_covers_its_resubmitted_copy(self) -> None:
        # Round 1 mailed 2026-10-01, round 2 (the resubmission) 2026-11-20; the
        # insurer then pays the round-1 original.
        first, again = copies(1, 2)
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=90.0)]
        late = date(2027, 3, 1)
        match([first, again], lines, self.cfg)
        self.assertEqual(status_of(first, self.cfg, late).status, PAID)
        for today in (TODAY, late):
            self.assertEqual(status_of(again, self.cfg, today).status, "Paid via s1")
        outcomes = [Outcome(o, status_of(o, self.cfg, late)) for o in (first, again)]
        self.assertEqual(
            [f.action for f in followups(outcomes, lines, self.cfg, [])],
            [],
            "no Resubmit follow-up",
        )
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected, c.waiting), (90.0, 0.0, 0.0))

    def test_paid_resubmission_supersedes_unmatched_original(self) -> None:
        # The resubmission corrected the date, so only the round-2 copy matches.
        first, again = copies(1, 2, dates=("2026-10-11", COPY_DATE))
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=90.0)]
        outcomes = self.outcomes([first, again], lines)
        self.assertIsNone(first.lines)
        self.assertEqual([oc.status.status for oc in outcomes], ["Resubmitted in s2", PAID])
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (90.0, 0.0))

    def test_partly_paid_original_covers_its_copy_at_the_paid_figure(self) -> None:
        first, again = copies(1, 2)
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=50.0)]
        outcomes = self.outcomes([first, again], lines)
        self.assertEqual([oc.status.status for oc in outcomes], [REDUCED, "Paid via s1"])
        self.assertEqual(outcomes[1].status.short, 0.0)
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (50.0, 0.0))
        self.assertNotIn(
            ACTION_RESUBMIT, [f.action for f in followups(outcomes, lines, self.cfg, [])]
        )

    def test_denied_original_does_not_cover_its_copy(self) -> None:
        first, again = copies(1, 2)
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=0.0)]
        match([first, again], lines, self.cfg)
        self.assertIsNone(again.paid_via)
        late = date(2027, 3, 1)
        self.assertEqual(status_of(first, self.cfg, late).status, NOT_PAID)
        self.assertEqual(status_of(again, self.cfg, TODAY).status, AWAITING)
        self.assertEqual(status_of(again, self.cfg, late).status, MISSING)
        late_outcomes = [Outcome(o, status_of(o, self.cfg, late)) for o in (first, again)]
        self.assertIn(
            ACTION_RESUBMIT, [f.action for f in followups(late_outcomes, lines, self.cfg, [])]
        )
        outcomes = [Outcome(o, status_of(o, self.cfg, TODAY)) for o in (first, again)]
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (0.0, 90.0))

    def test_denied_original_then_paid_resubmission_is_counted_once(self) -> None:
        first, again = copies(1, 2)
        lines = [
            line(0, when=COPY_DATE, claimed=100.0, paid=0.0),
            line(1, when=COPY_DATE, claimed=100.0, paid=90.0, stmt_date="2026-12-10", claim="C-2"),
        ]
        outcomes = self.outcomes([first, again], lines)
        self.assertEqual([oc.status.status for oc in outcomes], [NOT_PAID, PAID])
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (90.0, 0.0))

    def test_denied_first_copy_is_not_the_source_of_a_later_paid_one(self) -> None:
        cfg = self.three_mailed_rounds()
        rows = copies(1, 2, 3)
        lines = [
            line(0, when=COPY_DATE, claimed=100.0, paid=0.0),
            line(1, when=COPY_DATE, claimed=100.0, paid=90.0, stmt_date="2026-12-10", claim="C-2"),
        ]
        match(rows, lines, cfg)
        got = [status_of(o, cfg, TODAY).status for o in rows]
        self.assertEqual(got, [NOT_PAID, PAID, "Paid via s2"])
        outcomes = [Outcome(o, status_of(o, cfg, TODAY)) for o in rows]
        c = self.cap(compute_caps(cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected, c.waiting), (90.0, 0.0, 0.0))

    def test_three_copies_with_the_first_paid(self) -> None:
        cfg = self.three_mailed_rounds()
        rows = copies(1, 2, 3)
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=90.0)]
        match(rows, lines, cfg)
        late = date(2027, 6, 1)
        got = [status_of(o, cfg, late).status for o in rows]
        self.assertEqual(got, [PAID, "Resubmitted in s3", "Paid via s1"])
        outcomes = [Outcome(o, status_of(o, cfg, late)) for o in rows]
        c = self.cap(compute_caps(cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (90.0, 0.0))
        self.assertEqual(followups(outcomes, lines, cfg, []), [])

    def test_three_copies_with_the_middle_paid(self) -> None:
        cfg = self.three_mailed_rounds()
        rows = copies(1, 2, 3, dates=("2026-10-11", COPY_DATE, COPY_DATE))
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=90.0)]
        match(rows, lines, cfg)
        got = [status_of(o, cfg, TODAY).status for o in rows]
        self.assertEqual(got, ["Resubmitted in s3", PAID, "Paid via s2"])
        outcomes = [Outcome(o, status_of(o, cfg, TODAY)) for o in rows]
        c = self.cap(compute_caps(cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected), (90.0, 0.0))

    def test_unmailed_copy_of_a_paid_receipt_is_not_waiting(self) -> None:
        first, again = copies(1, 3)  # round 3 is not mailed
        lines = [line(0, when=COPY_DATE, claimed=100.0, paid=90.0)]
        outcomes = self.outcomes([first, again], lines)
        self.assertEqual(outcomes[1].status.status, "Paid via s1")
        c = self.cap(compute_caps(self.cfg, lines, outcomes, 2026))
        self.assertEqual((c.paid, c.expected, c.waiting), (90.0, 0.0, 0.0))

    def test_unmatched_copies_without_a_paid_copy_are_unchanged(self) -> None:
        first, again = copies(1, 2)
        outcomes = self.outcomes([first, again], [])
        self.assertEqual([oc.status.status for oc in outcomes], ["Resubmitted in s2", AWAITING])
        self.assertEqual(self.cap(compute_caps(self.cfg, [], outcomes, 2026)).expected, 90.0)

    def three_mailed_rounds(self):
        rounds = {**ROUNDS, 3: {"dir": "round-3", "mailed": "2026-12-01"}}
        env = ClaimsEnv(rounds=rounds)
        self.addCleanup(env.cleanup)
        return env.config()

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

    def test_receipts_before_coverage_start_use_no_cap_room(self) -> None:
        env = ClaimsEnv(
            plan={"contract": "999999", "coverage_pct": 80, "coverage_start": "2026-08-01"}
        )
        self.addCleanup(env.cleanup)
        cfg = env.config()
        before = receipt(rnd=2, amount=100.0, when="2026-07-15")  # mailed, awaiting
        inside = receipt(rnd=2, amount=50.0, when="2026-08-01")
        unmailed_before = receipt(rnd=3, amount=100.0, when="2026-07-20")
        rows = [before, inside, unmailed_before]
        match(rows, [], cfg)
        outcomes = [Outcome(o, status_of(o, cfg, TODAY)) for o in rows]
        c = next(
            r
            for r in compute_caps(cfg, [], outcomes, 2026)
            if r.person == "Pat" and r.group == "Chiro"
        )
        self.assertEqual((c.expected, c.waiting), (40.0, 0.0))

    def test_uncapped_groups_and_other_people_lines(self) -> None:
        rows = compute_caps(self.cfg, [line(0, person="Sam", paid=999.0)], [], 2026)
        self.assertNotIn("Vision", {r.group for r in rows})
        self.assertEqual(self.cap(rows).paid, 0.0)
        self.assertEqual(self.cap(rows, person="Sam").paid, 999.0)


if __name__ == "__main__":
    unittest.main()

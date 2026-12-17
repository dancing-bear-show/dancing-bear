"""Per-receipt status after matching: paid, reduced, missing, awaiting, ..."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .config import ClaimsConfig
from .match import MatchKind
from .receipts import Receipt
from .statements import StatementLine

PAID = "Paid"
REDUCED = "Paid (reduced)"
NOT_PAID = "NOT PAID"
WRONG_PERSON = " - wrong person"
NOT_MAILED = "Not mailed yet"
MISSING = "MISSING - resubmit"
AWAITING = "Awaiting statement"
RESUBMITTED = "Resubmitted in s{n}"
PAID_VIA = "Paid via s{n}"
NOT_ON_STATEMENT = "not on any statement"
# A paid figure this far under the expected share counts as reduced.
REDUCED_SLACK = 0.5
ZERO = 0.005


@dataclass
class ReceiptStatus:
    status: str
    eligible: float = 0.0
    paid: float = 0.0
    short: float = 0.0
    reason: str = ""
    lines: list[StatementLine] = field(default_factory=list)

    @property
    def wrong_person(self) -> bool:
        return self.status.endswith(WRONG_PERSON)


@dataclass
class Outcome:
    receipt: Receipt
    status: ReceiptStatus


def note_codes(lines: list[StatementLine]) -> list[str]:
    return list(dict.fromkeys(c for ln in lines for c in ln.notes))


def _base(o: Receipt, claimed: float, cfg: ClaimsConfig) -> tuple[float, float]:
    """(share of the lines that is this receipt's, amount the paid figure is judged on)."""
    if o.kind == MatchKind.AMOUNT_DIFFERS:
        group = cfg.group_by_name(o.group)
        if group is not None and group.fallback_base == "receipt":
            return 1.0, o.amount
        return 1.0, max(claimed, o.amount)
    return (o.amount / claimed if claimed else 1.0), o.amount


def _matched_status(o: Receipt, lines: list[StatementLine], cfg: ClaimsConfig) -> ReceiptStatus:
    claimed = sum(ln.claimed for ln in lines)
    share, base = _base(o, claimed, cfg)
    paid = sum(ln.paid for ln in lines) * share
    eligible = sum(ln.eligible for ln in lines) * share
    full = base * max(ln.pct for ln in lines) / 100
    if paid < ZERO:
        st = NOT_PAID
    elif paid < full - REDUCED_SLACK:
        st = REDUCED
    else:
        st = PAID
    if o.kind == MatchKind.OTHER_PERSON:
        st += WRONG_PERSON
    reason = "; ".join(cfg.notes.label(c) for c in note_codes(lines))
    # Clamped: an overpaid receipt must not offset another's shortfall in the
    # per-round sum.
    return ReceiptStatus(st, eligible, paid, max(full - paid, 0.0), reason, list(lines))


def status_of(o: Receipt, cfg: ClaimsConfig, today: date) -> ReceiptStatus:
    if o.lines:
        return _matched_status(o, o.lines, cfg)
    if o.paid_via is not None:
        # Before the mailed check: an unmailed copy of a paid invoice must not
        # be mailed again.
        return ReceiptStatus(
            PAID_VIA.format(n=o.paid_via), reason=f"paid on the s{o.paid_via} copy"
        )
    rnd = cfg.rounds[o.round]
    if not rnd.mailed:
        return ReceiptStatus(NOT_MAILED)
    if o.resub_in:
        return ReceiptStatus(RESUBMITTED.format(n=o.resub_in), reason=NOT_ON_STATEMENT)
    if rnd.received or (today - rnd.mailed).days > cfg.resubmit_after_days:
        return ReceiptStatus(MISSING, short=o.amount * cfg.plan.coverage, reason=NOT_ON_STATEMENT)
    return ReceiptStatus(AWAITING, reason=f"mailed {rnd.mailed.isoformat()}")

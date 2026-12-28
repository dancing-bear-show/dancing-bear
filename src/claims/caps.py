"""Calendar-year cap usage per person and capped group, in paid dollars.

paid so far  statement-line paid since max(coverage_start, Jan 1), direct-billed
             lines included — the insurer counts them against the same cap
expected     coverage x amount of mailed receipts not yet on a statement,
             dated in the same window as paid
             (MISSING receipts excluded: they will be resubmitted; a copy
             superseded by a later round's resubmission is counted once,
             through that later copy; a copy whose other copy was paid is
             counted once, through that line)
left         cap - paid - expected
headroom     max(left, 0) / coverage — receipt dollars that still fit
waiting      coverage x (MISSING + not-yet-mailed) receipt amounts in that window,
             paid copies excluded
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from .config_types import ClaimsConfig, Group
from .statements import StatementLine
from .status import MISSING, Outcome

OVER_CAP = "OVER CAP"
NEAR_CAP = "near cap"
OVER_SLACK = 0.5


@dataclass
class CapRow:
    person: str
    group: str
    cap: float
    paid: float
    expected: float
    left: float
    headroom: float
    waiting: float
    flag: str


def cap_flag(left: float, near_margin: float) -> str:
    if left < -OVER_SLACK:
        return OVER_CAP
    if left < near_margin:
        return NEAR_CAP
    return ""


def _window_start(cfg: ClaimsConfig, year: int) -> str:
    return max(cfg.plan.coverage_start, date(year, 1, 1)).isoformat()


def _cap_row(
    person: str,
    group: Group,
    cfg: ClaimsConfig,
    lines: list[StatementLine],
    outcomes: list[Outcome],
    year: int,
) -> CapRow:
    cap = group.cap or 0.0
    start, end = _window_start(cfg, year), f"{year}-12-31"
    cover = cfg.plan.coverage
    paid = sum(
        ln.paid
        for ln in lines
        if ln.person == person and ln.group == group.name and start <= ln.date <= end
    )
    mine = [
        oc
        for oc in outcomes
        if oc.receipt.person == person
        and oc.receipt.group == group.name
        and start <= oc.receipt.date <= end
    ]
    expected = waiting = 0.0
    for oc in mine:
        mailed = cfg.rounds[oc.receipt.round].mailed is not None
        is_missing = oc.status.status.startswith(MISSING)
        superseded = oc.receipt.resub_in is not None
        if oc.receipt.paid_via is not None:
            continue  # its invoice is already in paid, through the matched copy
        if not oc.receipt.lines and mailed and not is_missing and not superseded:
            expected += oc.receipt.amount * cover
        if is_missing or not mailed:
            waiting += oc.receipt.amount * cover
    left = cap - paid - expected
    flag = cap_flag(left, cfg.near_cap_margin)
    return CapRow(
        person=person,
        group=group.name,
        cap=cap,
        paid=round(paid, 2),
        expected=round(expected, 2),
        left=round(left, 2),
        headroom=round(max(left, 0) / cover, 2),
        waiting=round(waiting, 2),
        flag=flag,
    )


def compute_caps(
    cfg: ClaimsConfig, lines: list[StatementLine], outcomes: list[Outcome], year: int
) -> list[CapRow]:
    return [
        _cap_row(person, g, cfg, lines, outcomes, year)
        for person in cfg.people
        for g in cfg.groups
        if g.cap is not None
    ]

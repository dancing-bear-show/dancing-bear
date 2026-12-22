"""Match submitted receipts to statement lines.

Passes run in a fixed order; each consumes the statement lines it matches, so
an earlier, stricter pass always wins over a later, looser one:

a. exact            same person, date and amount; compatible group
b. DD/MM swap       a vendor's M/DD date was read as DD/MM; compatible group
c. other person     same date and amount, filed under someone else — only
                    within the receipt's group, never a direct-billed line
d. grouped          every unmatched receipt of one round+person+group (two or
                    more), summed, equals one line of that person and group
                    dated on one of the receipts' dates (or a DD/MM swap)
e. split            one receipt equals two lines (same person and group, date
                    or swap)
f. amount differs   only for groups with ``amount_fallback``: same person,
                    group and date (or swap), any amount

Groups are compared by name: a receipt's group comes from receipt_patterns, a
line's from statement_patterns. A same-day receipt in one group can therefore
never match a line in another. Passes a and b also accept a pair where either
side is unclassified (``Other``): an exact person+date+amount hit stays a match
when a description or category names no configured group.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from enum import StrEnum

from .config_types import OTHER_GROUP, ClaimsConfig
from .receipts import Receipt, mark_paid_copies
from .statements import StatementLine

AMOUNT_TOLERANCE = 0.01


class MatchKind(StrEnum):
    EXACT = "exact"
    SWAP = "swap"
    OTHER_PERSON = "other_person"
    GROUPED = "grouped"
    SPLIT = "split"
    AMOUNT_DIFFERS = "amount_differs"


def swap_dm(d: str) -> str | None:
    """2026-03-07 -> 2026-07-03; None when the day cannot be a month."""
    y, m, dd = d.split("-")
    return f"{y}-{dd}-{m}" if int(dd) <= 12 else None


def same_amount(a: float, b: float) -> bool:
    return abs(a - b) < AMOUNT_TOLERANCE


def _dates(o: Receipt) -> tuple[str, str | None]:
    return o.date, swap_dm(o.date)


Pred = Callable[[Receipt, StatementLine], bool]


def groups_compatible(a: str, b: str) -> bool:
    """Same group, or either side unclassified."""
    return a == b or OTHER_GROUP in (a, b)


def _same_person_amount_group(o: Receipt, ln: StatementLine) -> bool:
    return (
        ln.person == o.person
        and same_amount(ln.claimed, o.amount)
        and groups_compatible(ln.group, o.group)
    )


def _exact(o: Receipt, ln: StatementLine) -> bool:
    return ln.date == o.date and _same_person_amount_group(o, ln)


def _swapped(o: Receipt, ln: StatementLine) -> bool:
    return ln.date == swap_dm(o.date) and _same_person_amount_group(o, ln)


def _same_day_and_amount(o: Receipt, ln: StatementLine) -> bool:
    return ln.date == o.date and same_amount(ln.claimed, o.amount)


def _other_person(o: Receipt, ln: StatementLine) -> bool:
    # Same group, and never a direct-billed line: a sibling's same-day,
    # same-fee visit billed by the clinic is not a mis-filing of ours.
    eligible = ln.group == o.group and not ln.direct
    return eligible and ln.person != o.person and _same_day_and_amount(o, ln)


_SIMPLE_PASSES: tuple[tuple[MatchKind, Pred], ...] = (
    (MatchKind.EXACT, _exact),
    (MatchKind.SWAP, _swapped),
    (MatchKind.OTHER_PERSON, _other_person),
)


def _assign(o: Receipt, lines: list[StatementLine], kind: MatchKind, how: str) -> None:
    o.lines, o.kind, o.how = lines, kind.value, how


def _how(kind: MatchKind, lines: list[StatementLine]) -> str:
    if kind == MatchKind.SWAP:
        return "date read as DD/MM"
    if kind == MatchKind.OTHER_PERSON:
        return f"FILED UNDER {lines[0].person}"
    return ""


def _simple_passes(ours: list[Receipt], free: dict[int, StatementLine]) -> None:
    for kind, pred in _SIMPLE_PASSES:
        for o in ours:
            if o.lines is not None:
                continue
            # Greedy: an Other-group receipt takes the first compatible line,
            # even a same-group one a later receipt needed; caps use line.group.
            hit = next((ln for ln in free.values() if pred(o, ln)), None)
            if hit:
                del free[hit.id]
                _assign(o, [hit], kind, _how(kind, [hit]))


def _grouped_pass(ours: list[Receipt], free: dict[int, StatementLine]) -> None:
    pending: dict[tuple[int, str, str], list[Receipt]] = defaultdict(list)
    for o in ours:
        if o.lines is None:
            pending[(o.round, o.person, o.group)].append(o)
    for (_rnd, person, group), members in pending.items():
        # A lone receipt here would be a date-free match on amount alone.
        if len(members) < 2:
            continue
        total = round(sum(o.amount for o in members), 2)
        dates = {d for o in members for d in _dates(o) if d}
        hit = next(
            (
                ln
                for ln in free.values()
                if ln.person == person
                and ln.group == group
                and ln.date in dates
                and same_amount(ln.claimed, total)
            ),
            None,
        )
        if hit:
            del free[hit.id]
            for o in members:
                _assign(o, [hit], MatchKind.GROUPED, "grouped with other receipts on one line")


def _split_pass(ours: list[Receipt], free: dict[int, StatementLine]) -> None:
    for o in ours:
        if o.lines is not None:
            continue
        dates = _dates(o)
        cands = [
            ln
            for ln in free.values()
            if ln.person == o.person and ln.group == o.group and ln.date in dates
        ]
        pair = next(
            (
                (a, b)
                for i, a in enumerate(cands)
                for b in cands[i + 1 :]
                if same_amount(a.claimed + b.claimed, o.amount)
            ),
            None,
        )
        if pair:
            del free[pair[0].id], free[pair[1].id]
            _assign(o, list(pair), MatchKind.SPLIT, "split across 2 lines")


def _amount_differs_pass(
    ours: list[Receipt], free: dict[int, StatementLine], cfg: ClaimsConfig
) -> None:
    fallback = {g.name for g in cfg.groups if g.amount_fallback}
    for o in ours:
        if o.lines is not None or o.group not in fallback:
            continue
        dates = _dates(o)
        hit = next(
            (
                ln
                for ln in free.values()
                if ln.person == o.person and ln.group == o.group and ln.date in dates
            ),
            None,
        )
        if hit:
            del free[hit.id]
            _assign(
                o,
                [hit],
                MatchKind.AMOUNT_DIFFERS,
                f"AMOUNT DIFFERS: statement shows ${hit.claimed:,.2f}",
            )


def match(
    ours: list[Receipt], lines: list[StatementLine], cfg: ClaimsConfig
) -> dict[int, StatementLine]:
    """Match receipts in place; return the statement lines left unmatched, by id.

    Afterwards, an unmatched copy of an invoice whose other copy matched is
    marked ``paid_via`` that copy's round.
    """
    free = {ln.id: ln for ln in lines}
    for o in ours:
        o.lines, o.kind, o.how = None, "", ""
    _simple_passes(ours, free)
    _grouped_pass(ours, free)
    _split_pass(ours, free)
    _amount_differs_pass(ours, free, cfg)
    mark_paid_copies(ours)
    return free

"""Assemble a reconciliation: per-round summary, follow-ups, receipts, caps."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from core.cli_errors import CLIError, ExitCode

from .caps import CapRow, compute_caps
from .config_types import ClaimsConfig
from .match import match
from .receipts import Receipt, load_receipts
from .statements import (
    PaidDiffers,
    SkippedStatement,
    StatementLine,
    StatementSet,
    load_statements,
)
from .status import (
    MISSING,
    NOT_ON_STATEMENT,
    NOT_PAID,
    Outcome,
    ReceiptStatus,
    note_codes,
    status_of,
)

SHORT_SHOWN = 0.5


class NoStatementsError(CLIError):
    """Reconcile found no statements while receipts are awaiting them."""

    def __init__(self, message: str):
        super().__init__(
            message,
            ExitCode.ERROR,
            "run `claims statements import` first, or check statements_dir in claims.yaml",
        )


ACTION_RESUBMIT = "Resubmit"
ACTION_CHECK = "Check"
ACTION_FYI = "FYI"


@dataclass
class RoundSummary:
    round: str
    mailed: str
    received: str
    receipts: int
    claimed: float
    paid: float
    shortfall: float
    not_on_statement: int
    wrong_person: int
    status_counts: dict[str, int]
    note: str


@dataclass(frozen=True)
class FollowUp:
    action: str
    date: str
    person: str
    item: str
    ref: str
    amount: float
    why: str


@dataclass
class ReceiptRow:
    date: str
    person: str
    group: str
    provider: str
    invoice: str
    amount: float
    round: str
    status: str
    eligible: float | None
    paid: float | None
    short: float | None
    why: str
    claims: str
    statements: str
    # JSON only (read via asdict): decoded received part of each claim number.
    claim_received: list[str] = field(default_factory=list)  # noqa


@dataclass
class UnmatchedLine:
    date: str
    person: str
    desc: str
    claimed: float
    eligible: float
    paid: float
    paid_to: str
    claim: str
    why: str


@dataclass
class Reconciliation:
    as_of: str
    year: int
    coverage_pct: float
    statement_files: int
    statement_lines: int
    skipped: list[SkippedStatement]
    receipt_count: int
    empty_rounds: list[int]
    summary: list[RoundSummary]
    followups: list[FollowUp]
    receipts: list[ReceiptRow]
    caps: list[CapRow]
    unmatched: list[UnmatchedLine]
    notes: dict[str, str]
    warnings: list[str] = field(default_factory=list)
    workbook: str = ""


def _receipt_row(oc: Outcome, cfg: ClaimsConfig) -> ReceiptRow:
    o, st = oc.receipt, oc.status
    matched = bool(st.lines)
    claims = sorted({ln.claim for ln in st.lines})
    received = [cfg.plan.decode_claim_number(c).get("received", "") for c in claims]
    return ReceiptRow(
        date=o.date,
        person=o.person,
        group=o.group,
        provider=o.provider,
        invoice=o.invoice,
        amount=o.amount,
        round=f"s{o.round}",
        status=st.status,
        eligible=round(st.eligible, 2) if matched else None,
        paid=round(st.paid, 2) if matched else None,
        short=round(st.short, 2) if st.short > SHORT_SHOWN else None,
        why=(o.how + "; " if o.how else "") + st.reason,
        claims=", ".join(claims),
        statements=", ".join(sorted({ln.stmt_date for ln in st.lines})),
        claim_received=[r for r in received if r],
    )


def _receipt_followup(o: Receipt, st: ReceiptStatus, cfg: ClaimsConfig) -> FollowUp | None:
    if st.status.startswith(MISSING):
        action, why = ACTION_RESUBMIT, f"s{o.round}: {NOT_ON_STATEMENT}"
    elif st.wrong_person:
        action = f"Call {cfg.plan.insurer}: re-attribute"
        why = f"{o.how} (claim {st.lines[0].claim}); uses the wrong person's cap"
    elif st.status == NOT_PAID:
        action, why = ACTION_CHECK, "; ".join(cfg.notes.label(c) for c in note_codes(st.lines))
    else:
        return None
    return FollowUp(action, o.date, o.person, o.provider, o.invoice, o.amount, why)


def _line_followups(lines: list[StatementLine], cfg: ClaimsConfig) -> list[FollowUp]:
    return [
        FollowUp(
            ACTION_FYI,
            ln.date,
            ln.person,
            ln.desc,
            ln.claim,
            ln.claimed,
            f"{cfg.plan.insurer} note {code}: {cfg.notes.label(code)}",
        )
        for ln in lines
        for code in ln.notes
        if code in cfg.notes.actionable
    ]


def _statement_followups(paid_differs: list[PaidDiffers]) -> list[FollowUp]:
    # The kept copy's figures are the ones reconciled; a re-issue with other
    # paid amounts may be an adjustment, so it must reach the Follow-ups sheet.
    return [
        FollowUp(
            ACTION_CHECK,
            d.stmt_date,
            d.people,
            d.file,
            f"duplicate of {d.kept}",
            d.paid_change,
            "same statement, paid amounts differ: check for an adjustment",
        )
        for d in paid_differs
    ]


def followups(
    outcomes: list[Outcome],
    lines: list[StatementLine],
    cfg: ClaimsConfig,
    paid_differs: list[PaidDiffers],
) -> list[FollowUp]:
    todo = [f for oc in outcomes if (f := _receipt_followup(oc.receipt, oc.status, cfg))]
    todo += _line_followups(lines, cfg)
    todo += _statement_followups(paid_differs)
    return list(dict.fromkeys(todo))


def _count_key(st: ReceiptStatus) -> str:
    return st.status.split(" - ")[0] if st.wrong_person else st.status


def round_summaries(outcomes: list[Outcome], cfg: ClaimsConfig) -> list[RoundSummary]:
    out = []
    for n, rnd in cfg.rounds.items():
        mine = [oc for oc in outcomes if oc.receipt.round == n]
        if not mine:
            continue
        counts = Counter(_count_key(oc.status) for oc in mine)
        out.append(
            RoundSummary(
                round=f"s{n}",
                mailed=rnd.mailed.isoformat() if rnd.mailed else "-",
                received=rnd.received.isoformat() if rnd.received else "-",
                receipts=len(mine),
                claimed=round(sum(oc.receipt.amount for oc in mine), 2),
                paid=round(sum(oc.status.paid for oc in mine), 2),
                shortfall=round(sum(oc.status.short for oc in mine if oc.receipt.lines), 2),
                not_on_statement=sum(1 for oc in mine if not oc.receipt.lines),
                wrong_person=sum(1 for oc in mine if oc.status.wrong_person),
                status_counts=dict(sorted(counts.items())),
                note=rnd.note,
            )
        )
    return out


def _unmatched(free: dict[int, StatementLine], cfg: ClaimsConfig) -> list[UnmatchedLine]:
    return [
        UnmatchedLine(
            ln.date,
            ln.person,
            ln.desc,
            ln.claimed,
            ln.eligible,
            ln.paid,
            ln.direct,
            ln.claim,
            "; ".join(cfg.notes.label(c) for c in ln.notes),
        )
        for ln in sorted(free.values(), key=lambda ln: (ln.date, ln.person))
    ]


def build_reconciliation(
    cfg: ClaimsConfig,
    stmts: StatementSet,
    receipts: list[Receipt],
    empty_rounds: list[int],
    today: date,
) -> Reconciliation:
    """Match, assign statuses and compute caps from already-loaded inputs."""
    free = match(receipts, stmts.lines, cfg)
    outcomes = [
        Outcome(o, status_of(o, cfg, today))
        for o in sorted(receipts, key=lambda o: (o.date, o.person))
    ]
    return Reconciliation(
        as_of=today.isoformat(),
        year=today.year,
        coverage_pct=cfg.plan.coverage_pct,
        statement_files=len(stmts.files),
        statement_lines=len(stmts.lines),
        skipped=stmts.skipped,
        receipt_count=len(receipts),
        empty_rounds=empty_rounds,
        summary=round_summaries(outcomes, cfg),
        followups=followups(outcomes, stmts.lines, cfg, stmts.paid_differs),
        receipts=[_receipt_row(oc, cfg) for oc in outcomes],
        caps=compute_caps(cfg, stmts.lines, outcomes, today.year),
        unmatched=_unmatched(free, cfg),
        notes=dict(sorted(stmts.notes.items())),
    )


def reconcile(cfg: ClaimsConfig, today: date) -> Reconciliation:
    """Load statements and receipts, then reconcile.

    Statements load first: a StatementIntegrityError aborts before any receipt
    is judged, so no receipt is ever reported missing off a partial set.
    """
    stmts = load_statements(cfg)
    mailed = [n for n, r in cfg.rounds.items() if r.mailed]
    if not stmts.files and mailed:
        # Every mailed receipt would otherwise be reported missing.
        raise NoStatementsError(
            f"no statements loaded from {cfg.statements_dir} but round(s) "
            f"{', '.join(f's{n}' for n in mailed)} are mailed"
        )
    loaded = load_receipts(cfg)
    rec = build_reconciliation(cfg, stmts, loaded.receipts, loaded.empty_rounds, today)
    rec.warnings = loaded.warnings
    return rec
